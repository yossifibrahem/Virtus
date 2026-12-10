"""Exercise the native tool frontend through its actual JavaScript entry points."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_pi_tools_show_raw_request_and_return():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is unavailable')
    script = r'''
import assert from 'node:assert/strict';
import {getToolDisplayLabel, renderRunningArgs, renderToolBody} from './static/js/tool_ui.js';
import {registerAdapter} from './static/js/tool_adapters/registry.js';

registerAdapter({tools:['read'], renderResult:()=>'external override'});
for (const name of ['read', 'bash', 'edit', 'write']) {
  assert.equal(getToolDisplayLabel(name, {path:'a'}), name);
}
assert.equal(getToolDisplayLabel('extra', {description:'External tool'}), 'External tool');
const args = {path:'<unsafe>', offset:5, limit:2};
const result = {content:[{type:'text', text:'<script> & output'}], structuredContent:'<script> & output'};
const html = renderToolBody('read', args, result);
assert(html.includes('Request') && html.includes('Return'));
assert(html.includes('&quot;offset&quot;: 5'));
assert(html.includes('&quot;structuredContent&quot;'));
assert(html.includes('&lt;script&gt; &amp; output'));
assert(!html.includes('<script>') && !html.includes('external override'));
assert(renderRunningArgs('read', args).includes('&lt;unsafe&gt;'));
assert(renderToolBody('extra', {}, '<unsafe>').includes('&lt;unsafe&gt;'));
'''
    result = subprocess.run([node, '--input-type=module', '-e', script],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
