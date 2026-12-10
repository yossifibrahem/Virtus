"""Bounded workspace previews and file helpers for container workers."""
from __future__ import annotations
import base64
import io
import json
import os
from pathlib import Path
import re
import stat

TEXT_LIMIT = 32768
FILE_LIMIT = 1024 * 1024
MEDIA_LIMIT = 20 * FILE_LIMIT


def bounded(text, limit=TEXT_LIMIT):
    raw = text.encode('utf-8')
    if len(raw) <= limit:
        return text
    return raw[:limit - 160].decode('utf-8', 'ignore') + '\n[truncated; request a narrower range]'


def regular(path):
    # O_NONBLOCK prevents a swapped FIFO from hanging before fstat.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError('Only regular files are supported')
    return os.fdopen(fd, 'rb')


def read_bytes(path, limit):
    with regular(path) as f:
        if os.fstat(f.fileno()).st_size > limit:
            raise ValueError(f'File exceeds {limit} byte limit; use Bash for larger files')
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError('File grew beyond the input limit')
    return data


def selection(value, default, maximum):
    if value is None:
        return 1, default
    match = re.fullmatch(r'([1-9][0-9]*)[:-]([1-9][0-9]*)', value) if isinstance(value, str) else None
    if not match:
        raise ValueError('range must be inclusive start:end or start-end, starting at 1')
    start, end = map(int, match.groups())
    if end < start or end - start + 1 > maximum or end > 10000000:
        raise ValueError(f'Invalid range; select at most {maximum} items')
    return start, end


def image_block(raw):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 25000000
    with Image.open(io.BytesIO(raw)) as image:
        if image.width * image.height > 25000000:
            raise ValueError('Image exceeds 25 million pixels')
        image.seek(0)
        image.thumbnail((1600, 1600))
        output = io.BytesIO()
        image.convert('RGB').save(output, format='JPEG', quality=85)
    return {'mime': 'image/jpeg', 'data': base64.b64encode(output.getvalue()).decode('ascii')}


def visual_preview(path, range_value=None):
    suffix = path.suffix.lower()
    if suffix in {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.tiff'}:
        if range_value is not None:
            raise ValueError('range is not supported for images')
        return {'text': 'Image attached. Requires a vision-capable model.', 'images': [image_block(read_bytes(path, MEDIA_LIMIT))]}
    if suffix == '.ipynb':
        start, end = selection(range_value, 20, 200)
        notebook = json.loads(read_bytes(path, MEDIA_LIMIT))
        cells = notebook.get('cells')
        if not isinstance(cells, list):
            raise ValueError('Invalid notebook: missing cells')
        if start > len(cells) and cells:
            raise ValueError(f'Notebook has {len(cells)} cells')
        texts, images = [], []
        for number, cell in enumerate(cells[start - 1:end], start):
            source = cell.get('source', '')
            texts.append(f'Cell {number} ({cell.get("cell_type", "unknown")}):\n' + bounded(''.join(source)))
            for output in cell.get('outputs', []):
                data = output.get('data', {})
                texts.append(bounded(''.join(output.get('text', data.get('text/plain', '')))))
                if 'image/png' in data and len(images) < 5:
                    images.append(image_block(base64.b64decode(''.join(data['image/png']), validate=True)))
        return {'text': bounded('\n'.join(texts) + f'\n[{len(cells)} cells total]'), 'images': images,
                'start': start, 'end': min(end, len(cells)), 'total': len(cells)}
    raise ValueError("Unsupported visual preview")


def fingerprint(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
