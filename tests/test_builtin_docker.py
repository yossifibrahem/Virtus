"""Opt-in real Docker integration: VIRTUS_RUN_DOCKER_TESTS=1 pytest tests/test_builtin_docker.py."""
import json
import os
import threading
import uuid
import pytest
import builtin_tools as native
import container_files
import container_service as containers
import docker_cli
import advanced_config

pytestmark = pytest.mark.skipif(os.getenv('VIRTUS_RUN_DOCKER_TESTS') != '1', reason='Opt-in Docker integration')


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    image = os.getenv('VIRTUS_TEST_SANDBOX_IMAGE', 'virtus-sandbox:builtins-test')
    monkeypatch.setattr(containers, 'CONTAINER_PREFIX', 'virtus-integration-')
    monkeypatch.setattr(advanced_config, 'load_advanced_config', lambda: {
        'sandbox_image': image, 'container_memory': '512m', 'container_cpus': '1',
        'container_network': 'bridge', 'container_idle_timeout': 600, 'turn_timeout_seconds': 900,
        'max_file_preview_bytes': 512*1024, 'max_file_list_entries': 500,
        'max_upload_bytes': 50*1024*1024})
    rid = uuid.uuid4().hex
    try:
        containers.ensure_container(rid)
        yield rid
    finally:
        containers.stop_container(rid, strict=True)
        containers.delete_workspace(rid)


def test_native_tools_media_files_and_isolation(runtime):
    rid = runtime
    assert native.invoke(rid, 'write', {'path': 'nested/a.txt', 'content': 'alpha\nbeta\n'}) == {
        'content': [{'type': 'text', 'text': 'Successfully wrote to nested/a.txt'}],
    }
    read = native.invoke(rid, 'read', {'path': 'nested/a.txt', 'offset': 2, 'limit': 1})
    assert read['structuredContent'].startswith('beta\n\n')
    edit = native.invoke(rid, 'edit', {'path': 'nested/a.txt', 'edits': [
        {'oldText': 'beta', 'newText': 'gamma'},
    ]})
    assert edit['details']['firstChangedLine'] == 2
    assert native.invoke(rid, 'bash', {'command': 'cat nested/a.txt'})['structuredContent']['output'] == 'alpha\ngamma\n'
    script = "python -c \"from PIL import Image; Image.new('RGB',(20,20),'red').save('/workspace/picture.png')\""
    assert native.invoke(rid, 'bash', {'command': script})['structuredContent']['exit_code'] == 0
    assert native.invoke(rid, 'read', {'path': 'picture.png'})['structuredContent']['mimeType'] == 'image/png'
    result, status = container_files.operation(rid, 'download', '/workspace/nested/a.txt')
    assert status == 200 and result['data'] == b'alpha\ngamma\n'
    result, status = container_files.operation(rid, 'upload', name='test.txt', data=b'upload')
    assert status == 200
    assert native.invoke(rid, 'read', {'path': result['path']})['structuredContent'] == 'upload'
    native.invoke(rid, 'bash', {'command': 'ln -s /etc /workspace/escape; mv /workspace/uploads /workspace/previous-uploads; ln -s /etc /workspace/uploads'})
    assert container_files.operation(rid, 'preview', '/workspace/escape/passwd')[1] == 400
    assert container_files.operation(rid, 'upload', name='blocked', data=b'x')[1] == 400
    inspect = docker_cli.run(['inspect', containers.container_name(rid)])
    info = json.loads(inspect.stdout)[0]
    assert {m['Destination'] for m in info['Mounts']} == {'/workspace'}
    assert info['HostConfig']['PidsLimit'] == 256
    assert not info['HostConfig']['Privileged']
    assert 'no-new-privileges' in info['HostConfig']['SecurityOpt']
    probe = native.invoke(rid, 'bash', {'command': 'test -e /var/run/docker.sock'})
    assert probe['structuredContent']['exit_code'] == 1 and probe['isError']


def test_bash_timeout_cancel_flood_and_background_cleanup(runtime):
    rid = runtime
    result = native.invoke(rid, 'bash', {'command': "python -c \"print('HEAD'+'x'*1200000+'TAIL')\""})
    text = result['content'][0]['text']
    assert 'HEAD' not in text and 'TAIL' in text and 'Full output' in text
    assert 'line is 0B' not in text
    assert len(text.encode()) < 52000
    saved = result['details']['fullOutputPath']
    assert native.invoke(rid, 'read', {'path': saved})['details']['truncation']['firstLineExceedsLimit']
    assert result['structuredContent']['output'].startswith('HEAD')
    assert result['structuredContent']['full_output_path'] == saved
    native.invoke(rid, 'bash', {'command': 'setsid sleep 150 >/dev/null 2>&1 & echo started'})
    check = native.invoke(rid, 'bash', {'command': "pgrep -f '^sleep 150$'"})
    assert check['isError'] and check['content'][0]['text'].endswith('Command exited with code 1')
    result = native.invoke(rid, 'bash', {'command': 'echo started; sleep 150 & wait', 'timeout': .25})
    assert result['isError'] and result['content'][0]['text'] == 'started\n\n\nCommand timed out after 0.25 seconds'
    assert containers.get_status(rid) == 'running'
    cancel = threading.Event()
    timer = threading.Timer(1.5, cancel.set); timer.start()
    try:
        with pytest.raises(ValueError, match='cancelled'):
            native.invoke(rid, 'bash', {'command': 'sleep 150 & wait'}, cancel)
    finally:
        timer.cancel()
    assert containers.get_status(rid) == 'stopped'


def test_read_rejects_directories_and_special_files(runtime):
    native.invoke(runtime, 'bash', {'command': 'mkfifo pipe'})
    for path in ('pipe', '/workspace'):
        assert native.invoke(runtime, 'read', {'path': path})['isError']


def test_workspace_volume_survives_container_recreation(runtime):
    info = containers.ensure_container(runtime)
    native.invoke(runtime, 'write', {'path': 'persist.txt', 'content': 'retained'})
    containers.stop_container(runtime, strict=True)
    replacement = containers.ensure_container(runtime)
    assert replacement.volume_name == info.volume_name
    assert native.invoke(runtime, 'read', {'path': 'persist.txt'})['structuredContent'] == 'retained'
    inspected = json.loads(docker_cli.run(['inspect', containers.container_name(runtime)]).stdout)[0]
    assert inspected['Mounts'][0]['Type'] == 'volume'
    assert inspected['Mounts'][0]['Name'] == info.volume_name
