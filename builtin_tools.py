"""Native tool contracts. File and shell operations run inside the Docker sandbox."""
from __future__ import annotations

import json
import math

import advanced_config
import container_service
import docker_cli
import memory_service
import sandbox_runtime
import tool_media

MAX_WORKER_REQUEST_BYTES = 60 * 1024 * 1024
MAX_WORKER_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_BASH_TIMEOUT = 2_147_483.647


def schema(name, description, properties, required):
    return {
        'type': 'function',
        'function': {
            'name': name,
            'description': description,
            'parameters': {'type': 'object', 'properties': properties, 'required': required},
        },
    }


def parameter(kind, description):
    return {'type': kind, 'description': description}


# Pi v1.9.0's default coding tool set and JSON Schema contracts.
PI_SCHEMAS = [
    schema(
        'read',
        'Read the contents of a file. Supports text files and images (jpg, png, gif, webp, bmp). '
        'Images are sent as attachments. For text files, output is truncated to 2000 lines or 50KB '
        '(whichever is hit first). Use offset/limit for large files. When you need the full file, '
        'continue with offset until complete.',
        {
            'path': parameter('string', 'Path to the file to read (relative or absolute)'),
            'offset': parameter('number', 'Line number to start reading from (1-indexed)'),
            'limit': parameter('number', 'Maximum number of lines to read'),
        },
        ['path'],
    ),
    schema(
        'bash',
        'Execute a bash command in the current working directory. Returns stdout and stderr. '
        'Output is truncated to last 2000 lines or 50KB (whichever is hit first). If truncated, '
        'full output is saved to a temp file. Optionally provide a timeout in seconds.',
        {
            'command': parameter('string', 'Shell command to execute'),
            'timeout': parameter('number', 'Timeout in seconds (optional, no default timeout)'),
        },
        ['command'],
    ),
    schema(
        'edit',
        'Edit a single file using exact text replacement. Every edits[].oldText must match a unique, '
        'non-overlapping region of the original file. If two changes affect the same block or nearby '
        'lines, merge them into one edit instead of emitting overlapping edits. Do not include large '
        'unchanged regions just to connect distant changes.',
        {
            'path': parameter('string', 'Path to the file to edit (relative or absolute)'),
            'edits': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'oldText': parameter(
                            'string',
                            'Exact text for one targeted replacement. It must be unique in the original file '
                            'and must not overlap with any other edits[].oldText in the same call.',
                        ),
                        'newText': parameter('string', 'Replacement text for this targeted edit.'),
                    },
                    'required': ['oldText', 'newText'],
                },
                'description': (
                    'One or more targeted replacements. Each edit is matched against the original file, '
                    'not incrementally. Do not include overlapping or nested edits. If two changes touch '
                    'the same block or nearby lines, merge them into one edit instead.'
                ),
            },
        },
        ['path', 'edits'],
    ),
    schema(
        'write',
        "Write content to a file. Creates the file if it doesn't exist, overwrites if it does. "
        'Automatically creates parent directories.',
        {
            'path': parameter('string', 'Path to the file to write (relative or absolute)'),
            'content': parameter('string', 'Content to write to the file'),
        },
        ['path', 'content'],
    ),
]
PI_PARAMETERS = {tool['function']['name']: tool['function']['parameters'] for tool in PI_SCHEMAS}
PI_NAMES = frozenset(PI_PARAMETERS)
NAMES = PI_NAMES | {'update_memory'}

MEMORY_SCHEMA = schema(
    'update_memory',
    'Replace the global memory shared across chats. Keep concise, stable user facts and preferences; correct outdated entries. '
    'Do not store histories, secrets, transient tasks, or command state. Preserve still-valid entries.',
    {
        'content': {
            'type': 'string',
            'description': 'UTF-8 text, at most 32 KiB. An empty string clears all global memory.',
            'maxLength': memory_service.LIMIT,
        },
        'revision': {
            'type': 'string',
            'description': 'Current memory revision, copied unchanged from the injected memory context or a conflict response.',
            'minLength': 64,
            'maxLength': 64,
            'pattern': '^[0-9a-f]{64}$',
        },
    },
    ['content', 'revision'],
)

MEMORY_SCHEMA['function']['parameters']['additionalProperties'] = False


def available_schemas():
    return PI_SCHEMAS + ([MEMORY_SCHEMA] if memory_service.enabled() else [])


def validate_value(value, spec, label):
    kind = spec['type']
    if kind == 'object' and isinstance(value, dict):
        for key in spec['required']:
            if key not in value:
                raise ValueError(f'{label}.{key} is required')
        for key, child in spec['properties'].items():
            if key in value:
                validate_value(value[key], child, f'{label}.{key}')
    elif kind == 'array' and isinstance(value, list):
        for index, item in enumerate(value):
            validate_value(item, spec['items'], f'{label}[{index}]')
    elif kind == 'string' and isinstance(value, str):
        return
    elif kind == 'number' and (type(value) is int or type(value) is float and math.isfinite(value)):
        return
    else:
        raise ValueError(f'{label} must be of type {kind}')


def prepare(name, args):
    if name == 'edit' and isinstance(args, dict):
        # Pi accepts model-generated JSON strings and single objects for edits.
        edits = args.get('edits')
        if isinstance(edits, str):
            try:
                edits = json.loads(edits)
            except ValueError:
                pass
        if isinstance(edits, dict):
            edits = [edits]
        args = {**args, 'edits': edits}
    return args


def validate(name, args):
    if name in PI_NAMES:
        validate_value(args, PI_PARAMETERS[name], name)
        return
    if name != 'update_memory' or not isinstance(args, dict):
        raise ValueError('Unknown tool or arguments must be an object')
    spec = MEMORY_SCHEMA['function']['parameters']
    if set(args) != set(spec['required']):
        raise ValueError('Missing required arguments or unknown arguments')
    validate_value(args, spec, name)


def error_result(message):
    return {'content': [{'type': 'text', 'text': message}], 'isError': True}


def invoke(runtime_id, name, args, cancel=None):
    args = prepare(name, args)
    validate(name, args)
    if cancel and cancel.is_set():
        raise ValueError('Operation cancelled')
    if name == 'update_memory':
        try:
            state = memory_service.update(args['content'], args['revision'], require_enabled=True)
            return {'text': json.dumps({'revision': state['revision'], 'saved': True}, ensure_ascii=False)}
        except memory_service.Conflict:
            if not memory_service.enabled():
                raise ValueError('Global memory is disabled')
            return {'text': json.dumps({'error': 'Memory changed; merge current content before retrying', **memory_service.snapshot()}, ensure_ascii=False)}

    payload = json.dumps({'name': name, 'args': args}, ensure_ascii=True).encode()
    if len(payload) > MAX_WORKER_REQUEST_BYTES:
        raise ValueError('Tool request exceeds the sandbox transport limit')
    timeout = 30
    if name == 'bash':
        timeout = advanced_config.load_advanced_config()['turn_timeout_seconds']
        shell_timeout = args.get('timeout')
        if shell_timeout is not None and 0 < shell_timeout <= MAX_BASH_TIMEOUT:
            timeout = min(timeout, shell_timeout + 5)
    with sandbox_runtime.runtime_operation(runtime_id, cancel):
        code, raw, stderr = sandbox_runtime.docker_operation(
            runtime_id, ['/opt/venv/bin/python', '-Es', '/opt/virtus/sandbox_pi_tools.py'],
            payload, timeout, cancel, limit=MAX_WORKER_RESPONSE_BYTES,
        )
        if code == 125:
            docker_cli.run(['kill', container_service.container_name(runtime_id)], timeout=10)
            container_service._invalidate_mcp_pool(runtime_id)
            raise ValueError('Shared runtime stopped after command cleanup failed')
        if code:
            raise ValueError('Container worker failed: ' + stderr.decode('utf-8', 'replace'))
        return read_response(raw)


def read_response(raw):
    result = json.loads(raw)
    if not isinstance(result, dict) or not isinstance(result.get('content'), list):
        raise ValueError('Invalid worker response')
    for part in result['content']:
        if isinstance(part, dict) and part.get('type') == 'text' and isinstance(part.get('text'), str):
            continue
        if isinstance(part, dict) and part.get('type') == 'image':
            tool_media.decode_tool_image(part)
            continue
        raise ValueError('Invalid worker content')
    return result
