"""Native contracts, worker behavior, transport boundaries, and media ordering."""
import base64
import io
import json
import os
import threading
from unittest.mock import Mock
import pytest
import builtin_tools as native
import sandbox_runtime
import sandbox_pi_tools as worker
from sandbox_pi_bash import capture_tail
import sandbox_tools
import container_service
import store
import tool_media


@pytest.mark.parametrize('name,args', [
    ('bash', {'command': 'ls', 'timeout': True}), ('read', []),
    ('read', {'path': 'a', 'offset': '0x10'}), ('write', {'path': 'a', 'content': None}),
    ('edit', {'path': 'a', 'edits': {'oldText': 'x', 'newText': 'y'}}),
    ('edit', {'path': 'a', 'edits': '[{"oldText":"x","newText":"y"}]'}),
    ('edit', {'path': 'a', 'edits': [{'oldText': 'x'}]}),
])
def test_validation(name, args):
    with pytest.raises(ValueError):
        native.validate(name, args)


def test_pi_schema_shapes():
    parameters = native.PI_PARAMETERS
    assert list(parameters) == ['read', 'bash', 'edit', 'write']
    assert set(parameters['read']['properties']) == {'path', 'offset', 'limit'}
    assert parameters['bash']['properties']['timeout']['type'] == 'number'
    assert parameters['edit']['properties']['edits']['items']['required'] == ['oldText', 'newText']
    assert parameters['write']['required'] == ['path', 'content']
    assert all('additionalProperties' not in spec for spec in parameters.values())


def test_validation_error_omits_request_arguments():
    result = native.invoke('unused', 'write', {'path': 'file', 'content': ['file contents']})
    assert result == {
        'isError': True,
        'content': [{'type': 'text', 'text': 'write.content must be of type string'}],
    }


def test_edit_requires_edits_field():
    result = native.invoke('unused', 'edit', {'path': 'file', 'oldText': 'a', 'newText': 'b'})
    assert result['isError']
    assert result['content'][0]['text'] == 'edit.edits is required'


def test_read_raw_lines_and_continuation(tmp_path):
    path = tmp_path / 'file.txt'
    path.write_bytes(b'zero\r\n1: one\r\ntwo\nthree')
    result = worker.read(str(path), offset=2.0, limit=2)
    text = '1: one\r\ntwo\n\n[1 more lines in file. Use offset=4 to continue.]'
    assert result == {'content': [{'type': 'text', 'text': text}], 'structuredContent': text}
    assert worker.read(str(path))['structuredContent'] == 'zero\r\n1: one\r\ntwo\nthree'
    with pytest.raises(ValueError, match='Offset 5 is beyond end of file'):
        worker.read(str(path), offset=5)


@pytest.mark.parametrize('args,selected', [
    ({'offset': 0}, 'one\ntwo\nthree'),
    ({'offset': -1}, 'one\ntwo\nthree'),
    ({'offset': 2.5}, 'two\nthree'),
    ({'limit': 1.5}, 'one'),
    ({'limit': -1}, 'one\ntwo'),
    ({'limit': 0}, ''),
])
def test_read_pi_line_ranges(tmp_path, args, selected):
    path = tmp_path / 'file.txt'
    path.write_text('one\ntwo\nthree')
    assert worker.read(str(path), **args)['structuredContent'].split('\n\n')[0] == selected


def test_read_caps_bytes_and_lines(tmp_path):
    path = tmp_path / 'file with spaces.txt'
    path.write_text('row\n' * 2001)
    result = worker.read(str(path))
    assert result['details']['truncation']['outputLines'] == 2000
    assert result['structuredContent'].endswith('Use offset=2001 to continue.]')
    path.write_text('€' * 20000 + '\ntail')
    result = worker.read(str(path))
    assert result['details']['truncation']['firstLineExceedsLimit']
    assert f"sed -n '1p' '{path}' | head" in result['structuredContent']
    assert worker.read(str(path), offset=2)['structuredContent'] == 'tail'


def test_read_counts_final_lf_at_byte_limit(tmp_path):
    path = tmp_path / 'file.txt'
    path.write_bytes(b'a' * worker.MAX_BYTES + b'\n')
    result = worker.read(str(path))
    assert result['details']['truncation']['truncatedBy'] == 'bytes'
    assert 'Use offset=2 to continue.' in result['structuredContent']


def test_bash_tail_preserves_newline_when_retained_lines_fit():
    output, details, _ = capture_tail(io.BytesIO(b'a' * (5 * worker.MAX_BYTES) + b'\nlast\n'))
    assert output == 'last\n'
    assert details['truncatedBy'] == 'bytes'
    assert details['outputLines'] == 1
    assert not details['lastLinePartial']


def test_write_directory_reports_error(tmp_path):
    result = worker.execute('write', {'path': str(tmp_path), 'content': 'x'})
    assert result['isError']
    assert result['content'][0]['text'].startswith('EISDIR:')


def test_edit_batch_preserves_bom_line_endings_and_produces_diff(tmp_path):
    path = tmp_path / 'nested' / 'file.txt'
    assert worker.write(str(path), '\ufeffone\r\ntwo\n“three”\r\nuntouched  \n')['content'][0]['text'] == f'Successfully wrote to {path}'
    result = worker.edit(str(path), [
        {'oldText': 'one', 'newText': 'first'},
        {'oldText': '"three"', 'newText': 'third'},
    ])
    assert path.read_bytes() == '\ufefffirst\r\ntwo\nthird\r\nuntouched  \n'.encode()
    assert result['details']['firstChangedLine'] == 1
    assert '+1 first' in result['details']['diff']
    assert '+third\n' in result['details']['patch']


def test_edit_diff_counts_final_empty_line_for_number_width(tmp_path):
    path = tmp_path / 'file.txt'
    path.write_text('old\n' + 'row\n' * 8)
    result = worker.edit(str(path), [{'oldText': 'old', 'newText': 'new'}])
    assert result['details']['diff'].startswith('- 1 old\n+ 1 new\n')


def test_edit_diff_keeps_repeated_lines_outside_the_change(tmp_path):
    path = tmp_path / 'repeated.txt'
    path.write_text('same\n' * 800 + 'unique\n' + 'same\n' * 80)
    result = worker.edit(str(path), [{'oldText': 'unique', 'newText': 'changed'}])
    assert result['details']['firstChangedLine'] == 801
    assert '@@ -797,9 +797,9 @@' in result['details']['patch']


@pytest.mark.parametrize('old,match', [('one', 'occurrences'), ('missing', 'Could not find'), ('unique\none', 'overlap')])
def test_edit_failed_batch_leaves_original(tmp_path, old, match):
    path = tmp_path / 'edit.txt'
    original = 'one\nunique\none\n'
    path.write_text(original)
    with pytest.raises(ValueError, match=match):
        worker.edit(str(path), [{'oldText': 'unique', 'newText': 'changed'}, {'oldText': old, 'newText': ''}])
    assert path.read_text() == original


def test_notebook_preview_is_not_executed(tmp_path):
    path = tmp_path / 'a.ipynb'
    path.write_text(json.dumps({'cells': [{'cell_type': 'code', 'source': ['raise Exception()'],
                                         'outputs': [{'text': ['saved output']}]}]}))
    result = sandbox_tools.visual_preview(path)['text']
    assert 'raise Exception()' in result and 'saved output' in result


def test_capture_bounds_worker_response_and_counts_overflow():
    capture = sandbox_runtime.Capture(4)
    capture.add(b'abc')
    capture.add(b'def')
    assert capture.value() == b'abcd'
    assert capture.total == 6


def test_tool_uses_structured_stdin_never_host_shell(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(container_service, 'ensure_container', lambda *a: SimpleNamespace(reset_reason=''))
    call = Mock(return_value=(0, b'{"content":[{"type":"text","text":"ok"}]}', b''))
    monkeypatch.setattr(sandbox_runtime, 'docker_operation', call)
    native.invoke('runtime', 'read', {'path': '$(touch /host);file'})
    args = call.call_args.args
    assert args[1] == ['/opt/venv/bin/python', '-Es', '/opt/virtus/sandbox_pi_tools.py']
    assert json.loads(args[2])['args']['path'] == '$(touch /host);file'


def test_cancel_before_lock_does_not_execute(monkeypatch):
    call = Mock(); monkeypatch.setattr(sandbox_runtime, 'docker_operation', call)
    cancel = threading.Event(); cancel.set()
    with pytest.raises(ValueError, match='cancelled'):
        native.invoke('runtime', 'bash', {'command': 'echo x'}, cancel)
    call.assert_not_called()


def test_media_conversation_scoping_and_order(tmp_virtus):
    a, b = store.create(), store.create()
    image = {'type': 'image', 'data': base64.b64encode(b'\xff\xd8\xfftest').decode(), 'mimeType': 'image/jpeg'}
    _, refs, _ = tool_media.prepare_result(a['id'], {'content': [image]})
    assert store.get_image(b['id'], refs[0]) is None
    messages = [{'role': 'tool', 'content': 'image', '_tool_media': refs}, {'role': 'tool', 'content': 'other'}]
    expanded = tool_media.expand(messages, a['id'])
    assert [m['role'] for m in expanded] == ['tool', 'tool', 'user']
    assert '_tool_media' not in expanded[0]
    assert len(messages) == 2


def test_unexpected_mount_rejected(monkeypatch, tmp_path):
    from types import SimpleNamespace
    mounts = [{'Type': 'volume', 'RW': True, 'Destination': '/workspace', 'Name': str(tmp_path)},
              {'Type': 'bind', 'RW': True, 'Destination': '/host', 'Source': '/'}]
    monkeypatch.setattr(container_service, '_run', lambda args: SimpleNamespace(returncode=0, stdout=json.dumps(mounts)))
    assert not container_service._mounts_match(mounts, str(tmp_path))
    mounts.pop()
    assert container_service._mounts_match(mounts, str(tmp_path))


def test_native_schemas_injected_without_mcp(tmp_virtus, monkeypatch):
    import chat_turn_service as turns
    conv = store.create()
    observed = []
    def stream(*args, **kwargs):
        observed.append(kwargs)
        if len(observed) == 1:
            yield {'type': 'tool_calls', 'calls': [{'id': 'call1', 'function': {'name': 'write', 'arguments': '{"path":"x","content":"ok"}'}}]}
        else:
            yield {'type': 'text', 'content': 'done'}
        yield {'type': 'done'}
    monkeypatch.setattr(turns.stream_module, 'stream_chat_completion', stream)
    monkeypatch.setattr(turns, 'openai_client', lambda body: None)
    monkeypatch.setattr(turns, '_inject_memory', lambda messages: messages)
    result = {'content': [{'type': 'text', 'text': 'Successfully wrote to x'}]}
    invoke = Mock(return_value=result)
    monkeypatch.setattr(native, 'invoke', invoke)
    events = []
    turns.run_persistent_chat_turn({'conv_id': conv['id'], 'messages': [], 'auto_generate_titles': False}, threading.Event(), 'test', events.append)
    assert {t['function']['name'] for t in observed[0]['tools']} == native.NAMES
    invoke.assert_called_once()
    assert next(e['result'] for e in events if e['type'] == 'tool_result') == result
    assert not any(e['type'] == 'tool_approval' for e in events)


def test_runtime_serialization_and_idle_exemption(monkeypatch):
    import time
    entered = threading.Event()
    release = threading.Event()
    order = []
    def first():
        with sandbox_runtime.runtime_operation('shared'):
            order.append('first')
            entered.set()
            release.wait(2)
    def second():
        entered.wait(2)
        with sandbox_runtime.runtime_operation('shared'):
            order.append('second')
    a = threading.Thread(target=first); b = threading.Thread(target=second)
    a.start(); b.start(); entered.wait(2)
    assert sandbox_runtime.is_active('shared')
    assert order == ['first']
    release.set(); a.join(2); b.join(2)
    assert order == ['first', 'second']
    assert not sandbox_runtime.is_active('shared')


def test_forged_worker_media_is_rejected(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(container_service, 'ensure_container', lambda *a: SimpleNamespace(reset_reason=''))
    result = json.dumps({'content': [{'type': 'image', 'mimeType': 'text/html', 'data': 'PHNjcmlwdD4='}]}).encode()
    monkeypatch.setattr(sandbox_runtime, 'docker_operation', lambda *a, **k: (0, result, b''))
    with pytest.raises(ValueError, match='worker content'):
        native.invoke('runtime', 'read', {'path': 'x.png'})


def test_shared_memory_read_is_bounded(tmp_path, monkeypatch):
    import memory_service
    path = tmp_path / 'memory.json'
    with path.open('wb') as f:
        f.write(b'x' * 32768)
        f.truncate(100000000)
    monkeypatch.setattr(memory_service, 'MEMORY_FILE', path)
    with pytest.raises(ValueError, match='too large'):
        memory_service.read()


def test_nested_runtime_operations_stay_active():
    with sandbox_runtime.runtime_operation('nested'):
        with sandbox_runtime.runtime_operation('nested'):
            assert sandbox_runtime.is_active('nested')
        assert sandbox_runtime.is_active('nested')
        cancel = threading.Event(); cancel.set()
        with pytest.raises(ValueError):
            with sandbox_runtime.runtime_operation('nested', cancel):
                pass
        assert sandbox_runtime.is_active('nested')
    assert not sandbox_runtime.is_active('nested')


def test_idle_reaper_cannot_stop_an_active_runtime(monkeypatch):
    stopped = Mock()
    monkeypatch.setattr(container_service._adv_cfg, 'load_advanced_config', lambda: {'container_idle_timeout': 1})
    monkeypatch.setattr(container_service, 'get_status', lambda cid: 'running')
    monkeypatch.setattr(container_service, 'stop_container_process', stopped)
    entered, release = threading.Event(), threading.Event()
    def active():
        with sandbox_runtime.runtime_operation('busy'):
            entered.set()
            release.wait(2)
    thread = threading.Thread(target=active)
    thread.start()
    try:
        assert entered.wait(2)
        container_service._last_used['busy'] = 0
        container_service._reap_once()
        stopped.assert_not_called()
    finally:
        release.set()
        thread.join(2)


def test_runtime_locks_are_reclaimed():
    import gc
    with sandbox_runtime.runtime_operation('temporary-lock'):
        assert 'temporary-lock' in sandbox_runtime._LOCKS
    gc.collect()
    assert 'temporary-lock' not in sandbox_runtime._LOCKS


def test_tool_media_does_not_read_conversation_history(tmp_virtus):
    from unittest.mock import patch

    conversation = store.create('Images')
    images = [{'type': 'image', 'data': base64.b64encode(b'image-' + bytes([i])).decode(),
               'mimeType': 'image/jpeg'} for i in range(3)]
    with patch.object(store, 'load', wraps=store.load) as load:
        _, refs, _ = tool_media.prepare_result(conversation['id'], {'content': images})
        assert load.call_count == 0
    messages = [{'role': 'tool', 'content': 'images', '_tool_media': refs}]
    with patch.object(store, 'load', wraps=store.load) as load:
        expanded = tool_media.expand(messages, conversation['id'])
        assert load.call_count == 0
    assert len(expanded[-1]['content']) == 4
