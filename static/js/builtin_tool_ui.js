import { escapeHtml } from './format.js';

export const tools = new Map([
  ['edit', { action: 'Edit', running: 'Editing', done: 'Edited', targets: ['a file', 'files'], usesPath: true, icon: 'edit' }],
  ['write', { action: 'Write', running: 'Writing', done: 'Wrote', targets: ['a file', 'files'], usesPath: true, icon: 'filePlus' }],
  ['read', { action: 'Read', running: 'Reading', done: 'Read', targets: ['a file', 'files'], usesPath: true, icon: 'file' }],
  ['bash', { action: 'Run', running: 'Running', done: 'Ran', targets: ['a command', 'commands'], icon: 'mcpBash' }],
  ['update_memory', { action: 'Update', running: 'Updating', done: 'Updated', targets: ['memory', 'memory'], icon: 'mcpMemory' }],
]);

const argumentLabels = new Map([
  ['path', 'Path'], ['command', 'Command'], ['timeout', 'Timeout (seconds)'],
  ['offset', 'Start line'], ['limit', 'Line limit'], ['content', 'Content'], ['revision', 'Revision'],
]);
const toolImagePath = /^\/api\/conversations\/[\w-]+\/tool-media\/[a-f\d]{64}\.(?:png|jpeg|gif|webp)$/;

export function getBuiltinToolHeader(name, args, phase, result) {
  const tool = tools.get(name);
  if (!tool) return null;
  const status = phase === 'result' ? getResultStatus(name, result) : phase;
  const action = tool[status] ?? tool.action;
  const path = tool.usesPath && typeof args?.path === 'string' ? args.path : '';
  const filenamePath = path.replace(/\/+$/, '');
  const subject = filenamePath.slice(filenamePath.lastIndexOf('/') + 1) || path;
  const activity = `${action} ${tool.targets[0]}`;
  const displayPath = path.length > 240 ? `…${path.slice(-239)}` : path;
  return {
    label: subject ? action : activity,
    title: displayPath ? `${action} ${displayPath}` : activity,
    activity,
    subject: subject.length > 160 ? `…${subject.slice(-159)}` : subject,
    status,
    changes: name === 'edit' && status === 'done' ? countChanges(result?.details?.patch) : null,
  };
}

export function summarizeActivity(steps) {
  const counts = new Map();
  let failed = 0;
  for (const { toolName, toolStatus } of steps) {
    if (toolStatus === 'done') counts.set(toolName, (counts.get(toolName) ?? 0) + 1);
    if (toolStatus === 'failed') failed += 1;
  }
  const phrases = [];
  for (const [name, tool] of tools) {
    const count = counts.get(name);
    if (!count) continue;
    const [single, plural] = tool.targets;
    phrases.push(`${tool.done.toLowerCase()} ${count > 1 ? plural : single}`);
  }
  if (failed) phrases.push(`${failed} ${failed === 1 ? 'tool failed' : 'tools failed'}`);
  const label = phrases.join(', ');
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function parseMemoryResult(result) {
  if (typeof result !== 'string') return result;
  try { return JSON.parse(result); } catch { return result; }
}

function getResultStatus(name, result) {
  if (result?.isError === true) return 'failed';
  if (name === 'bash') {
    const code = result?.structuredContent?.exit_code;
    if (Number.isInteger(code) && code !== 0) return 'failed';
  }
  if (name === 'update_memory') {
    const data = parseMemoryResult(result);
    if (data?.isError === true || data?.error || data?.saved === false
      || (typeof data === 'string' && data.startsWith('Error: '))) return 'failed';
  }
  return 'done';
}

function codeBlock(value) {
  const content = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  return `<pre class="tr-result"><code>${escapeHtml(content ?? '')}</code></pre>`;
}

function note(text) {
  return `<div class="native-tool-note">${escapeHtml(text)}</div>`;
}

function section(label, body) {
  return `<div class="tr-section"><div class="tr-section-label">${escapeHtml(label)}</div>${body}</div>`;
}

export function renderArgs(args = {}) {
  return Object.entries(args ?? {}).map(([key, value]) => {
    if (key === 'edits' && Array.isArray(value) && value.length) {
      const edits = value.map(edit => {
        if (typeof edit?.oldText !== 'string' || typeof edit?.newText !== 'string') return codeBlock(edit);
        return `<div class="native-tool-replacement">
          ${section('Before', edit.oldText === '' ? note('Empty') : codeBlock(edit.oldText))}
          ${section('After', edit.newText === '' ? note('Empty') : codeBlock(edit.newText))}
        </div>`;
      }).join('');
      return section('Replacements', `<div class="native-tool-parts">${edits}</div>`);
    }
    return section(argumentLabels.get(key) ?? key, value === '' ? note('Empty') : codeBlock(value));
  }).join('');
}

function patchLineType(line, index) {
  if (index < 2 || line.startsWith('@')) return 'marker';
  if (line.startsWith('+')) return 'added';
  if (line.startsWith('-')) return 'removed';
  return '';
}

function countChanges(patch) {
  if (typeof patch !== 'string') return null;
  const changes = { added: 0, removed: 0 };
  patch.split('\n').forEach((line, index) => {
    const type = patchLineType(line, index);
    if (type === 'added' || type === 'removed') changes[type] += 1;
  });
  return changes.added || changes.removed ? changes : null;
}

function renderPatch(patch) {
  const lines = patch.split('\n').map((line, index) => {
    const type = patchLineType(line, index);
    return type ? `<span class="native-tool-diff-${type}">${escapeHtml(line)}</span>` : escapeHtml(line);
  });
  return `<pre class="tr-result"><code>${lines.join('\n')}</code></pre>`;
}

function renderResult(name, args, result) {
  if (name === 'update_memory') {
    const data = parseMemoryResult(result);
    if (data?.saved === true || typeof data?.error === 'string') {
      const message = typeof data.error === 'string' ? data.error : 'Memory updated.';
      return section('Result', codeBlock(message))
        + (typeof data.revision === 'string' ? section('Revision', codeBlock(data.revision)) : '')
        + (typeof data.content === 'string' ? section('Current memory', data.content ? codeBlock(data.content) : note('Empty')) : '');
    }
  }

  if (!Array.isArray(result?.content)) {
    return section('Result', result == null || result === '' ? note('No output') : codeBlock(result));
  }

  const parts = result.content.map(part => {
    if (part?.type === 'text' && typeof part.text === 'string') {
      return part.text ? codeBlock(part.text) : note(name === 'read' ? 'Empty file' : 'No output');
    }
    if (part?.type === 'image') {
      if (typeof part.data !== 'string' || !toolImagePath.test(part.data)) return note('Image preview unavailable');
      const alt = typeof args?.path === 'string' && args.path ? args.path : 'Tool result image';
      return `<img class="native-tool-image" src="${escapeHtml(part.data)}" alt="${escapeHtml(alt)}" loading="lazy" decoding="async">`;
    }
    return codeBlock(part);
  }).join('');
  const { structuredContent, details } = result;
  const content = parts || note('No output');
  if (name === 'bash') return renderCommandOutput(content, structuredContent, details?.truncation);
  const label = name === 'read' && !result.isError ? 'Contents' : 'Result';
  const output = section(label, `<div class="native-tool-parts">${content}</div>`);
  if (name === 'edit' && typeof details?.patch === 'string' && details.patch) {
    return output + section('Changes', renderPatch(details.patch));
  }
  return output;
}

function renderCommandOutput(content, result, truncation) {
  const stats = [];
  if (Number.isInteger(result?.exit_code)) stats.push(`Exit code ${result.exit_code}`);
  if (Number.isFinite(result?.wall_time_seconds)) stats.push(`${result.wall_time_seconds} s`);
  const output = section('Output', `<div class="native-tool-parts">${stats.length ? note(stats.join(' · ')) : ''}${content}</div>`);
  if (!truncation || typeof result?.output !== 'string') return output;
  const label = result.truncated ? 'Show more output' : 'Show full output';
  return output + `<details class="native-tool-captured"><summary>${label}</summary>${codeBlock(result.output)}</details>`;
}

export function renderBody(name, args, result) {
  const request = renderArgs(args);
  return (request ? `<details class="native-tool-request"><summary>Request</summary>${request}</details>` : '')
    + renderResult(name, args, result);
}
