"""Exercise the native tool frontend through its actual JavaScript entry points."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_builtin_tools_render_status_and_readable_output():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is unavailable')
    script = r'''
import assert from 'node:assert/strict';
import {getBuiltinToolHeader, getToolDisplayLabel, renderRunningArgs, renderToolBody} from './static/js/tool_ui.js';
import {registerAdapter} from './static/js/tool_adapters/registry.js';

registerAdapter({tools:['read'], renderResult:()=>'external override'});
const header = (name, phase, result, args) => getBuiltinToolHeader(name, args, phase, result);
assert.equal(header('read', 'queued').status, 'queued');
assert.equal(header('read', 'running', null, {path:'src/a.js'}).subject, 'a.js');
assert.equal(header('read', 'result', 'file contents', {path:'src/a.js'}).title, 'Read src/a.js');
const commandArgs = {command:'ls\npwd'};
for (const phase of ['running', 'result']) {
  const bash = header('bash', phase, null, commandArgs);
  assert.equal(bash.subject, '');
  assert(!bash.title.includes('ls'));
}
assert.match(renderRunningArgs('bash', commandArgs), /<code>ls\npwd<\/code>/);
assert.equal(header('write', 'result', {isError:true}).status, 'failed');
assert.equal(header('read', 'result', 'Older text result').status, 'done');
assert.equal(header('update_memory', 'result', '{"error":"Conflict"}').status, 'failed');
assert.equal(getToolDisplayLabel('extra', {description:'External tool'}), 'External tool');
const args = {path:'<unsafe>', offset:5, limit:2};
const image = {type:'image', data:`/api/conversations/abc/tool-media/${'a'.repeat(64)}.png`};
const result = {content:[{type:'text', text:'\n<script> & output'}, image], structuredContent:'<script> & output'};
const html = renderToolBody('read', args, result);
assert.match(html, /<summary>Request<\/summary>/);
assert.match(html, /Start line<\/div><pre class="tr-result"><code>5<\/code>/);
assert.equal(html.match(/&lt;script&gt; &amp; output/g)?.length, 1);
assert(html.includes('<code>\n&lt;script&gt;') && html.includes(`src="${image.data}"`));
assert(!html.includes('<script>') && !html.includes('external override'));
assert(renderRunningArgs('read', args).includes('&lt;unsafe&gt;'));
assert(!renderToolBody('read', {}, {content:[{...image, data:'//example.com/image.png'}]}).includes('<img'));
const bash = {content:[{type:'text', text:'tail'}], details:{truncation:{}},
  structuredContent:{exit_code:3, wall_time_seconds:0.2, output:'head\ntail'}};
assert.equal(header('bash', 'result', bash).status, 'failed');
assert.match(renderToolBody('bash', {}, bash), /Exit code 3 · 0.2 s[\s\S]*Show full output/);
const editResult = {content:[{type:'text', text:'Applied'}], details:{patch:'--- a\n+++ a\n@@ -1 +1 @@\n-<old>\n+++ new'}};
assert.deepEqual(header('edit', 'result', editResult).changes, {added:1, removed:1});
const edit = renderToolBody('edit', {}, editResult);
assert.match(edit, /native-tool-diff-removed">-&lt;old&gt;[\s\S]*native-tool-diff-added">\+\+\+ new/);
assert.match(renderToolBody('update_memory', {}, '{"saved":true,"revision":"abc"}'), /Memory updated\.[\s\S]*Revision/);
assert(renderToolBody('extra', {}, '<unsafe>').includes('&lt;unsafe&gt;'));
'''
    result = subprocess.run([node, '--input-type=module', '-e', script],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
