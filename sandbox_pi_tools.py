"""Container-only implementation of Pi's default coding tools."""
from __future__ import annotations

import base64
import codecs
import errno
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import unicodedata
from urllib.parse import unquote, urlsplit

from sandbox_tools import fingerprint, regular
from sandbox_pi_bash import MAX_BYTES, MAX_LINES, run_bash, size_label
from sandbox_pi_edit import apply_edits

CHUNK = 64 * 1024
IMAGE_INPUT_LIMIT = 20 * 1024 * 1024
IMAGE_BASE64_LIMIT = 4.5 * 1024 * 1024
IMAGE_TYPES = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'GIF': 'image/gif',
               'WEBP': 'image/webp', 'BMP': 'image/bmp'}
PATH_SPACES = re.compile(r'[\u00a0\u2000-\u200a\u202f\u205f\u3000]')


def text_result(text, **fields):
    return {'content': [{'type': 'text', 'text': text}], **fields}


def resolve_path(value, *, reading=False):
    value = PATH_SPACES.sub(' ', value.removeprefix('@'))
    if value == '~' or value.startswith('~/'):
        value = os.path.expanduser(value)
    if value.startswith('file://'):
        url = urlsplit(value)
        if url.netloc.lower() not in ('', 'localhost') or re.search('%2f', url.path, re.I):
            raise ValueError('Invalid local file URL')
        value = unquote(url.path)
    path = os.path.abspath(value)
    if reading and not os.path.exists(path):
        nfd = unicodedata.normalize('NFD', path)
        variants = (re.sub(r' (AM|PM)\.', '\u202f' + r'\1.', path, flags=re.I), nfd,
                    path.replace("'", '’'), nfd.replace("'", '’'))
        path = next((item for item in variants if os.path.exists(item)), path)
    return Path(path)


def logical_lines(file):
    """Yield each LF-delimited line's bounded UTF-8 prefix and full decoded size."""
    while True:
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        prefix = bytearray()
        size = 0
        while True:
            block = file.readline(CHUNK)
            newline = block.endswith(b'\n')
            finished = newline or not block
            raw = decoder.decode(block[:-1] if newline else block, final=finished).encode()
            prefix.extend(raw[:max(0, MAX_BYTES - size)])
            size += len(raw)
            if finished:
                break
        yield bytes(prefix), size
        if not newline:
            break


def select_text(file, path, offset, limit):
    start = max(0, (offset or 1) - 1)
    end = start + limit if limit is not None else None
    start_index = int(start)
    if end is not None and end < 0:
        # JavaScript Array.slice interprets a negative endpoint from EOF.
        count = 1 + sum(block.count(b'\n') for block in iter(lambda: file.read(CHUNK), b''))
        file.seek(0)
        end_index = max(0, count + int(end)) if int(end) else 0
    else:
        end_index = int(end) if end is not None else None

    head = []
    selected = total_bytes = shown_bytes = first_size = 0
    reason = None
    last_size = 0
    for index, (line, size) in enumerate(logical_lines(file)):
        if index < start_index or (end_index is not None and index >= end_index):
            continue
        if not selected:
            first_size = size
        total_bytes += size + bool(selected)
        selected += 1
        last_size = size
        if reason:
            continue
        cost = size + bool(head)
        if len(head) == MAX_LINES:
            reason = 'lines'
        elif shown_bytes + cost > MAX_BYTES:
            reason = 'bytes'
        else:
            head.append(line)
            shown_bytes += cost

    total_file_lines = index + 1
    if start >= total_file_lines:
        raise ValueError(f'Offset {offset:g} is beyond end of file ({total_file_lines} lines total)')
    total_lines = selected - (last_size == 0) if total_bytes else 0
    display_start = start + 1
    content = b'\n'.join(head).decode('utf-8')
    if total_lines <= MAX_LINES and total_bytes <= MAX_BYTES:
        if reason == 'lines' and last_size == 0:
            content += '\n'
        if limit is not None and start + limit < total_file_lines:
            selected_end = min(start + limit, total_file_lines)
            content += f'\n\n[{total_file_lines - selected_end:g} more lines in file. Use offset={selected_end + 1:g} to continue.]'
        return text_result(content, structuredContent=content)

    details = {
        'content': content, 'truncated': True, 'truncatedBy': reason,
        'totalLines': total_lines, 'totalBytes': total_bytes, 'outputLines': len(head),
        'outputBytes': shown_bytes, 'lastLinePartial': False,
        'firstLineExceedsLimit': first_size > MAX_BYTES, 'maxLines': MAX_LINES, 'maxBytes': MAX_BYTES,
    }
    if first_size > MAX_BYTES:
        text = (f'[Line {display_start:g} is {size_label(first_size)}, exceeds {size_label(MAX_BYTES)} limit. '
                f"Use bash: sed -n '{display_start:g}p' {path} | head -c {MAX_BYTES}]")
    else:
        end_line = display_start + len(head) - 1
        cap = f' ({size_label(MAX_BYTES)} limit)' if reason == 'bytes' else ''
        text = f'{content}\n\n[Showing lines {display_start:g}-{end_line:g} of {total_file_lines}{cap}. Use offset={end_line + 1:g} to continue.]'
    return text_result(text, details={'truncation': details}, structuredContent=text)


def image_format(prefix):
    if prefix.startswith(b'\xff\xd8\xff') and prefix[3:4] != b'\xf7':
        return 'JPEG'
    if prefix.startswith(b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR'):
        position = 8
        while position + 8 <= len(prefix):
            kind = prefix[position + 4:position + 8]
            if kind == b'acTL':
                return None
            if kind == b'IDAT':
                break
            position += int.from_bytes(prefix[position:position + 4], 'big') + 12
        return 'PNG'
    if prefix.startswith((b'GIF87a', b'GIF89a')):
        return 'GIF'
    if prefix[:4] == b'RIFF' and prefix[8:12] == b'WEBP':
        return 'WEBP'
    if len(prefix) >= 26 and prefix.startswith(b'BM'):
        size = int.from_bytes(prefix[2:6], 'little')
        offset = int.from_bytes(prefix[10:14], 'little')
        header = int.from_bytes(prefix[14:18], 'little')
        if offset >= 14 + header and (not size or 26 <= offset < size):
            planes = prefix[22:26] if header == 12 else prefix[26:30] if 40 <= header <= 124 else b''
            if len(planes) == 4 and planes[:2] == b'\x01\0' and int.from_bytes(planes[2:], 'little') in (1, 4, 8, 16, 24, 32):
                return 'BMP'
    return None


def encode_image(image, kind, **options):
    output = io.BytesIO()
    image.save(output, kind, **options)
    return output.getvalue()


def resize_image(image, data, kind):
    from PIL.Image import Resampling

    width, height = image.size
    if max(width, height) <= 2000 and (len(data) + 2) // 3 * 4 < IMAGE_BASE64_LIMIT:
        return data, kind, width, height
    scale = 2000 / max(width, height, 2000)
    width, height = (max(1, math.floor(side * scale + .5)) for side in (width, height))
    while True:
        resized = image.resize((width, height), resample=Resampling.LANCZOS)
        png = encode_image(resized.convert('RGBA'), 'PNG')
        color = resized.convert('RGB')
        jpeg = encode_image(color, 'JPEG', quality=80)
        candidates = sorted(((png, 'PNG'), (jpeg, 'JPEG')), key=lambda entry: len(entry[0]))
        for candidate, encoding in candidates:
            if (len(candidate) + 2) // 3 * 4 < IMAGE_BASE64_LIMIT:
                return candidate, encoding, width, height
        for quality in (85, 70, 55, 40):
            candidate = encode_image(color, 'JPEG', quality=quality)
            if (len(candidate) + 2) // 3 * 4 < IMAGE_BASE64_LIMIT:
                return candidate, 'JPEG', width, height
        if width == height == 1:
            raise ValueError('No resize fits the inline image limit')
        width, height = (max(1, side * 3 // 4) for side in (width, height))


def image_result(file, kind):
    from PIL import Image, ImageOps

    original_mime = IMAGE_TYPES[kind]
    try:
        data = file.read(IMAGE_INPUT_LIMIT + 1)
        if len(data) > IMAGE_INPUT_LIMIT:
            raise ValueError('Image exceeds the sandbox input limit')
        with Image.open(io.BytesIO(data)) as original:
            image = ImageOps.exif_transpose(original)
            width, height = image.size
            converted = kind == 'BMP'
            if converted:
                kind = 'PNG'
                data = encode_image(image.convert('RGBA'), kind)
            data, kind, resized_width, resized_height = resize_image(image, data, kind)
    except (OSError, ValueError, Image.DecompressionBombError):
        reason = 'converted to a supported inline image format' if kind == 'BMP' else 'resized below the inline image size limit'
        text = f'Read image file [{original_mime}]\n[Image omitted: could not be {reason}.]'
        return text_result(text, structuredContent=text)

    mime = IMAGE_TYPES[kind]
    text = f'Read image file [{mime}]'
    if converted:
        text += f'\n[Image converted from {original_mime} to {mime}.]'
    if (width, height) != (resized_width, resized_height):
        scale = width / resized_width
        text += (f'\n[Image: original {width}x{height}, displayed at {resized_width}x{resized_height}. '
                 f'Multiply coordinates by {scale:.2f} to map to original image.]')
    image = {'type': 'image', 'data': base64.b64encode(data).decode('ascii'), 'mimeType': mime}
    result = text_result(text, structuredContent={**image, 'note': text})
    result['content'].append(image)
    return result


def read(path, offset=None, limit=None):
    resolved = resolve_path(path, reading=True)
    if resolved.is_dir():
        raise ValueError('EISDIR: illegal operation on a directory, read')
    try:
        file = regular(resolved)
    except FileNotFoundError as error:
        raise ValueError(f"ENOENT: no such file or directory, access '{resolved}'") from error
    except PermissionError as error:
        raise ValueError(f"EACCES: permission denied, access '{resolved}'") from error
    with file:
        kind = image_format(file.read(4100))
        file.seek(0)
        return image_result(file, kind) if kind else select_text(file, path, offset, limit)


def atomic_write(target, content, revision, mode):
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(prefix='.virtus-', dir=target.parent, delete=False) as file:
            temp_name = file.name
            file.write(content.encode())
            os.fchmod(file.fileno(), mode)
            file.flush()
            os.fsync(file.fileno())
        if (fingerprint(target) if target.exists() else None) != revision:
            raise ValueError('File changed concurrently; reread it before editing')
        os.replace(temp_name, target)
        temp_name = None
    finally:
        if temp_name:
            os.unlink(temp_name)


def destination(path):
    target = resolve_path(path).resolve()
    if target.exists():
        mode = target.stat().st_mode
        if not stat.S_ISREG(mode):
            raise ValueError('Target must be a regular file')
        return target, fingerprint(target), stat.S_IMODE(mode) & 0o777
    return target, None, 0o644


def write(path, content):
    target, revision, mode = destination(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, content, revision, mode)
    return text_result(f'Successfully wrote to {path}')


def edit(path, edits):
    if not edits:
        raise ValueError('Edit tool input is invalid. edits must contain at least one replacement.')
    target, revision, mode = destination(path)
    if revision is None:
        raise ValueError(f'Could not edit file: {path}. Error code: ENOENT.')
    with regular(target) as file:
        raw = file.read().decode('utf-8', 'replace')
    content, details = apply_edits(raw, edits, path)
    atomic_write(target, content, revision, mode)
    return text_result(f'Successfully replaced {len(edits)} block(s) in {path}.', details=details)


def execute(name, args):
    try:
        if name == 'read':
            return read(args['path'], args.get('offset'), args.get('limit'))
        if name == 'bash':
            return run_bash(args['command'], args.get('timeout'))
        if name == 'edit':
            return edit(args['path'], args['edits'])
        if name == 'write':
            return write(args['path'], args['content'])
        raise ValueError('Unknown tool')
    except OSError as error:
        code = errno.errorcode.get(error.errno)
        text = str(error) if code is None else f'{code}: {error.strerror}' + (f", '{error.filename}'" if error.filename else '')
    except ValueError as error:
        text = str(error)
    return text_result(text, isError=True)


if __name__ == '__main__':
    request = json.loads(sys.stdin.buffer.read(60 * 1024 * 1024 + 1))
    print(json.dumps(execute(request['name'], request['args']), ensure_ascii=True))
