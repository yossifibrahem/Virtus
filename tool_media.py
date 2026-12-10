"""Conversation-scoped tool images, kept out of persisted model text."""
import base64

import store

MAX_IMAGE_BYTES = 5 * 1024 * 1024
SUPPORTED_IMAGE_TYPES = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}


def without_images(messages: list[dict]) -> list[dict]:
    """Build a text-only provider request without changing stored history."""
    output = []
    for message in messages:
        content = message.get('content')
        if isinstance(content, list) and any(part.get('type') == 'image_url' for part in content):
            parts = []
            notice_added = False
            for part in content:
                if part.get('type') == 'image_url':
                    if not notice_added:
                        parts.append('Image unavailable: this model does not support image inputs.')
                        notice_added = True
                else:
                    parts.append(part.get('text', ''))
            message = {**message, 'content': '\n'.join(parts)}
        output.append(message)
    return output


def decode_tool_image(image):
    mime = image.get('mimeType')
    data = image.get('data')
    if not isinstance(mime, str) or mime not in SUPPORTED_IMAGE_TYPES or not isinstance(data, str):
        raise ValueError('Invalid worker content')
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError as exc:
        raise ValueError('Invalid worker content') from exc
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError('Image too large')
    return raw


def prepare_result(conv_id, result):
    """Put image bytes in conversation storage and use references in the chat log."""
    content, text, refs = [], [], []
    for part in result['content']:
        if part['type'] == 'image':
            ref = store.save_image(conv_id, decode_tool_image(part), part['mimeType'])
            if ref is None:
                raise ValueError('Conversation not found')
            refs.append(ref)
            part = {**part, 'data': f'/api/conversations/{conv_id}/tool-media/{ref}'}
        else:
            text.append(part['text'])
        content.append(part)
    display = {**result, 'content': content}
    structured = result.get('structuredContent')
    if refs and isinstance(structured, dict) and structured.get('type') == 'image':
        visual = next(part for part in content if part['type'] == 'image')
        display['structuredContent'] = {**structured, 'data': visual['data']}
    return '\n'.join(text), refs, display


def expand(messages, conv_id):
    """Emit visual context only after ALL tool responses in a batch."""
    output, pending = [], []

    def flush():
        if pending:
            output.append({'role': 'user', 'content': [
                {'type': 'text', 'text': 'Visual results from the preceding read tool calls (not a new user request).'}, *pending]})
            pending.clear()

    for message in messages:
        if message.get('role') != 'tool':
            flush()
        clean = {k: v for k, v in message.items() if k != '_tool_media'}
        if isinstance(clean.get('content'), list):
            clean['content'] = [_expand_image(part, conv_id) for part in clean['content']]
        output.append(clean)
        for ref in message.get('_tool_media', [])[:5]:
            image = store.get_image(conv_id, ref)
            if image is not None and len(image['data']) <= MAX_IMAGE_BYTES:
                pending.append(_model_image(image))
    flush()
    return output


def _expand_image(part, conv_id):
    if part.get('type') != 'image_ref':
        return part
    image = store.get_image(conv_id, part.get('ref', ''))
    if image is None:
        raise ValueError('Attached image no longer available')
    return _model_image(image)


def _model_image(image):
    data = base64.b64encode(image['data']).decode('ascii')
    return {'type': 'image_url', 'image_url': {'url': f"data:{image['mime_type']};base64,{data}"}}
