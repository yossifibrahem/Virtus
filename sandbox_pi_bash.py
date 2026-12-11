"""Run Bash with Pi's result format and Virtus's Linux process cleanup."""
from __future__ import annotations

import codecs
import ctypes
import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import time

MAX_LINES = 2000
MAX_BYTES = 50 * 1024
STRUCTURED_BYTES = 1024 * 1024


def size_label(size):
    if size < 1024:
        return f'{size}B'
    if size < 1024 * 1024:
        return f'{size / 1024:.1f}KB'
    return f'{size / (1024 * 1024):.1f}MB'


def reap_descendants():
    # Linux reparents orphaned grandchildren to the worker, even after setsid().
    children = Path(f'/proc/self/task/{os.getpid()}/children')
    for _ in range(100):
        while True:
            try:
                if not os.waitpid(-1, os.WNOHANG)[0]:
                    break
            except ChildProcessError:
                return
        for pid in children.read_text().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(.01)
    # The host stops the shared runtime if the worker cannot confirm cleanup.
    raise SystemExit(125)


def capture_tail(file):
    total_bytes = newlines = line_size = 0
    tail = b''
    starts_at_boundary = True
    decoder = codecs.getincrementaldecoder('utf-8-sig')('replace')
    while True:
        block = file.read(64 * 1024)
        decoded = decoder.decode(block, final=not block)
        encoded = decoded.encode()
        total_bytes += len(encoded)
        tail += encoded
        if len(tail) > 4 * MAX_BYTES:
            start = len(tail) - 2 * MAX_BYTES
            while tail[start] & 0xc0 == 0x80:
                start += 1
            starts_at_boundary = tail[start - 1] == 10
            tail = tail[start:]
        _, newline, last = decoded.rpartition('\n')
        if newline:
            newlines += decoded.count('\n')
            line_size = len(last.encode())
        else:
            line_size += len(encoded)
        if not block:
            break
    total_lines = newlines + bool(line_size)
    tail_text = tail.decode('utf-8', 'ignore')
    if total_lines <= MAX_LINES and total_bytes <= MAX_BYTES:
        return tail_text, None, None

    if not starts_at_boundary:
        _, separator, remaining = tail_text.partition('\n')
        if separator and remaining.strip():
            tail_text = remaining
    output, output_lines, reason, partial = truncate_tail(tail_text)
    details = {
        'content': output, 'truncated': True,
        'truncatedBy': reason or ('bytes' if total_bytes > MAX_BYTES else 'lines'),
        'totalLines': total_lines, 'totalBytes': total_bytes,
        'outputLines': output_lines, 'outputBytes': len(output.encode()),
        'lastLinePartial': partial, 'firstLineExceedsLimit': False,
        'maxLines': MAX_LINES, 'maxBytes': MAX_BYTES,
    }
    return output, details, line_size


def truncate_tail(text):
    lines = text.removesuffix('\n').split('\n')
    if len(text.encode()) <= MAX_BYTES and len(lines) <= MAX_LINES:
        return text, len(lines), None, False

    shown = []
    used = 0
    reason = 'lines'
    partial = False
    for line in reversed(lines):
        if len(shown) == MAX_LINES:
            break
        raw = line.encode()
        separator = bool(shown)
        if used + len(raw) + separator > MAX_BYTES:
            reason = 'bytes'
            remaining = MAX_BYTES - used - separator
            if remaining > 0 and (not shown or line.strip() and not any(item.strip() for item in shown)):
                shown.append(raw[-remaining:].decode('utf-8', 'ignore'))
                partial = True
            break
        shown.append(line)
        used += len(raw) + separator
    if len(shown) == MAX_LINES:
        reason = 'lines'
    return '\n'.join(reversed(shown)), len(shown), reason, partial


def full_output(file, path, elapsed, code):
    size = file.seek(0, os.SEEK_END)
    file.seek(0)
    result = {'truncated': size > STRUCTURED_BYTES, 'exit_code': code, 'wall_time_seconds': elapsed}
    if size > STRUCTURED_BYTES:
        half = STRUCTURED_BYTES // 2
        head = codecs.getincrementaldecoder('utf-8-sig')('replace').decode(file.read(half))
        file.seek(-half, os.SEEK_END)
        tail = file.read()
        first = next((index for index, byte in enumerate(tail) if byte & 0xc0 != 0x80), len(tail))
        result['output'] = f'{head}\n\n[... {size - STRUCTURED_BYTES} bytes omitted ...]\n\n{tail[first:].decode("utf-8-sig", "replace")}'
        result['full_output_path'] = path
    else:
        result['output'] = file.read().decode('utf-8-sig', 'replace')
    return result


def collect_output(shell, log, timeout, started):
    deadline = started + timeout if timeout is not None else None
    idle_deadline = None
    exited_at = None
    timed_out = False
    stop_capture = None
    exit_before_timeout = None
    with selectors.DefaultSelector() as streams:
        streams.register(shell.stdout, selectors.EVENT_READ)
        while True:
            now = time.monotonic()
            code = shell.poll()
            if code is not None:
                if not streams.get_map() or any(end is not None and now >= end for end in (idle_deadline, stop_capture)):
                    return code, timed_out, exit_before_timeout, now - started
                if exited_at is None:
                    exited_at = now
                    idle_deadline = now + .1
            if deadline is not None and now >= deadline:
                timed_out = True
                stop_capture = now + .1
                if exited_at is not None and exited_at < deadline:
                    exit_before_timeout = (code, round((exited_at - started) * 10) / 10)
                try:
                    os.killpg(shell.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                deadline = None
            # Poll process exit even when a background descendant owns the output pipe.
            wait = min(target - now for target in (now + .02, deadline, idle_deadline, stop_capture) if target is not None)
            for key, _ in streams.select(max(0, wait)):
                block = os.read(key.fd, 64 * 1024)
                if block:
                    log.write(block)
                    if exited_at is not None:
                        idle_deadline = time.monotonic() + .1
                else:
                    streams.unregister(key.fileobj)


def run_bash(command, timeout=None):
    if timeout is not None:
        if timeout <= 0:
            raise ValueError('Invalid timeout: must be a finite number of seconds')
        if timeout > 2147483.647:
            raise ValueError('Invalid timeout: maximum is 2147483.647 seconds')
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0):
        raise ValueError('Could not enable command-process cleanup')

    started = time.monotonic()
    keep_log = False
    with tempfile.NamedTemporaryFile(prefix='pi-bash-', suffix='.log', delete=False) as file:
        try:
            with subprocess.Popen(['/bin/bash', '-c', command], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True) as shell:
                try:
                    code, timed_out, exit_before_timeout, duration = collect_output(shell, file, timeout, started)
                finally:
                    if shell.poll() is None:
                        shell.kill()
                        shell.wait()
                    reap_descendants()

            elapsed = math.floor(duration * 10 + .5) / 10
            if code < 0:
                code = 128 - code
            file.seek(0)
            output, truncation, last_line_size = capture_tail(file)
            text = output if timed_out else output or '(no output)'
            result = {'content': [{'type': 'text', 'text': text}]}
            if truncation:
                keep_log = True
                start = truncation['totalLines'] - truncation['outputLines'] + 1
                end = truncation['totalLines']
                if truncation['lastLinePartial']:
                    shown = size_label(len(output.partition('\n')[0].encode()))
                    selection = f'last {shown} of line {start}'
                    if start == end and last_line_size:
                        selection += f' (line is {size_label(last_line_size)})'
                else:
                    cap = f' ({size_label(MAX_BYTES)} limit)' if truncation['truncatedBy'] == 'bytes' else ''
                    selection = f'lines {start}-{end} of {end}{cap}'
                text += f'\n\n[Showing {selection}. Full output: {file.name}]'
                result['details'] = {'truncation': truncation, 'fullOutputPath': file.name}
            if timed_out:
                text = (text + '\n\n' if text else '') + f'Command timed out after {timeout:g} seconds'
                if exit_before_timeout is not None:
                    exit_code, seconds = exit_before_timeout
                    text += (f'. The shell exited with code {exit_code} after {seconds:g} seconds, '
                             'but background processes it started kept writing output until the timeout.')
                result = {'content': [{'type': 'text', 'text': text}], 'isError': True}
            else:
                result['structuredContent'] = full_output(file, file.name, elapsed, code)
                if code:
                    text += f'\n\nCommand exited with code {code}'
                    result['isError'] = True
                result['content'][0]['text'] = text
            return result
        finally:
            if not keep_log:
                os.unlink(file.name)
