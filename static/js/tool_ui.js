import * as mcp from './mcp_tool_ui.js';
import { formatArgsHtml } from './tool_format.js';
import { escapeHtml } from './format.js';

const nativeTools = new Set(['read', 'bash', 'edit', 'write', 'update_memory']);
const isNative = name => nativeTools.has(name);
function rawBlock(value) {
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  return `<pre class="tr-result">${escapeHtml(text ?? '')}</pre>`;
}

export { formatArgsHtml };

export const getToolDisplayLabel = (name, args = {}) => isNative(name) ? name : mcp.getToolDisplayLabel(name, args);
export const getToolUsingLabel = name => isNative(name) ? '' : mcp.getToolUsingLabel(name);
export const getToolIcon = (name, icons, tools, settings) => isNative(name) ? icons.toolDefault : mcp.getToolIcon(name, icons, tools, settings);
export const renderRunningArgs = (name, args) => isNative(name) ? rawBlock(args) : formatArgsHtml(args);

export function renderToolBody(name, args, result) {
  if (!isNative(name)) return mcp.renderToolBody(name, args, result);
  return `
    <div class="tr-section"><div class="tr-section-label">Request</div>${rawBlock(args)}</div>
    <div class="tr-section"><div class="tr-section-label">Return</div>${rawBlock(result)}</div>`;
}
