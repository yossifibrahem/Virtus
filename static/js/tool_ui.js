import * as mcp from './mcp_tool_ui.js';
import * as builtin from './builtin_tool_ui.js';
import { formatArgsHtml } from './tool_format.js';

export { formatArgsHtml };
export { getToolDisplayLabel, getToolUsingLabel } from './mcp_tool_ui.js';
export { getBuiltinToolHeader } from './builtin_tool_ui.js';

export function getToolIcon(name, icons, mcpTools, settings) {
  const iconKey = builtin.tools.get(name)?.icon;
  return iconKey ? (icons[iconKey] || icons.toolDefault) : mcp.getToolIcon(name, icons, mcpTools, settings);
}
export const renderRunningArgs = (name, args) => builtin.tools.has(name) ? builtin.renderArgs(args) : formatArgsHtml(args);

export function renderToolBody(name, args, result) {
  return builtin.tools.has(name) ? builtin.renderBody(name, args, result) : mcp.renderToolBody(name, args, result);
}
