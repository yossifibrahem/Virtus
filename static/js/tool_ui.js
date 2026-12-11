import * as mcp from './mcp_tool_ui.js';
import { formatArgsHtml } from './tool_format.js';
import { escapeHtml } from './format.js';

const nativeToolIcons = new Map([
  ['read', 'file'],
  ['bash', 'mcpBash'],
  ['edit', 'edit'],
  ['write', 'filePlus'],
  ['update_memory', 'mcpMemory'],
]);
const isNative = name => nativeToolIcons.has(name);
function rawBlock(value) {
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  return `<pre class="tr-result">${escapeHtml(text ?? '')}</pre>`;
}

export { formatArgsHtml };

export const getToolDisplayLabel = (name, args = {}) => isNative(name) ? name : mcp.getToolDisplayLabel(name, args);
export const getToolUsingLabel = name => isNative(name) ? '' : mcp.getToolUsingLabel(name);
export function getToolIcon(name, icons, tools, settings) {
  const iconKey = nativeToolIcons.get(name);
  return iconKey ? (icons[iconKey] || icons.toolDefault) : mcp.getToolIcon(name, icons, tools, settings);
}
export const renderRunningArgs = (name, args) => isNative(name) ? rawBlock(args) : formatArgsHtml(args);

export function renderToolBody(name, args, result) {
  if (!isNative(name)) return mcp.renderToolBody(name, args, result);
  return `
    <div class="tr-section"><div class="tr-section-label">Request</div>${rawBlock(args)}</div>
    <div class="tr-section"><div class="tr-section-label">Return</div>${rawBlock(result)}</div>`;
}
