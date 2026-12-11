// Tool strip rendering: using → approval → running → result states.

import { createElement, setVisible } from './dom.js';
import { ICONS } from './icons.js';
import { state } from './state.js';
import { escapeHtml } from './format.js';
import {
  getToolDisplayLabel, getToolUsingLabel, formatArgsHtml, renderToolBody, getToolIcon,
  getBuiltinToolHeader, renderRunningArgs,
} from './tool_ui.js';
import { scrollToBottom } from './renderer_core.js';
import { prepareAssistantRow, attachCollapsible, tryGroupBlock, updateGroupLabel, setWorkLogProcessing } from './renderer_groups.js';

function getToolIconSvg(toolName) {
  return getToolIcon(toolName, ICONS, state.mcpTools, state.mcpServerSettings);
}

const builtinStatusLabels = { queued: 'Queued', failed: 'Failed' };

function renderBuiltinHeaderDetails(header) {
  if (!header) return '';
  const { subject, status, changes } = header;
  const statusText = builtinStatusLabels[status];
  return `
    ${subject ? `<span class="native-tool-subject">${escapeHtml(subject)}</span>` : ''}
    ${changes ? `<span class="native-tool-changes">+${changes.added} −${changes.removed}</span>` : ''}
    ${statusText ? `<span class="native-tool-status ${status}">${statusText}</span>` : ''}
    ${status === 'running' ? '<span class="native-tool-progress group-progress" aria-hidden="true"></span>' : ''}`;
}

function applyToolResultStrip(strip, toolName, args, result, displayName = '') {
  const builtin = getBuiltinToolHeader(toolName, args, 'result', result);
  const manuallyToggled = builtin && strip.dataset.manualToggle === '1';
  const expanded = manuallyToggled ? strip.classList.contains('open') : !state.hideToolBlocks;
  const restoreFocus = builtin && strip.contains(document.activeElement);
  const label = builtin?.label || getToolDisplayLabel(toolName, args) || displayName;
  const title = builtin?.title || label;

  strip.className = `tool-strip tool-strip-result tool-inline${builtin ? ' native-tool' : ''}${expanded ? ' open' : ''}`;
  strip.dataset.toolName = toolName;
  if (builtin) strip.dataset.toolStatus = builtin.status;
  strip.innerHTML = `
    <button class="tr-summary" title="${escapeHtml(title)}">
      <span class="tr-chevron" aria-hidden="true">${ICONS.chevronRight}</span>
      <span class="tool-icon" aria-hidden="true">${getToolIconSvg(toolName)}</span>
      <span class="tr-tool-name">${escapeHtml(label)}</span>
      ${renderBuiltinHeaderDetails(builtin)}
    </button>
    <div class="tr-body" ${builtin ? 'tabindex="0" role="region" aria-label="Tool details"' : ''} style="${expanded ? '' : 'display:none'}">${renderToolBody(toolName, args, result)}</div>`;

  attachCollapsible(strip, {
    headerSelector:  '.tr-summary',
    bodySelector:    '.tr-body',
    chevronSelector: '.tr-chevron',
  });
  if (restoreFocus) strip.querySelector('.tr-summary')?.focus({ preventScroll: true });
}

function popApprovalOutOfGroup(strip) {
  const group = strip.closest('.block-group');
  const body = group?.querySelector('.group-body');
  if (!group || !body) return;

  const placeholder = createElement('span', { className: 'group-popout-placeholder' });
  placeholder.hidden = true;
  body.insertBefore(placeholder, strip);
  group.after(strip);
  strip.hidden = false;

  strip._groupPlaceholder = placeholder;
  updateGroupLabel(group);
}

function restorePoppedApproval(strip) {
  const placeholder = strip._groupPlaceholder;
  if (!placeholder?.parentNode) return;

  const group = placeholder.closest('.block-group');
  placeholder.parentNode.replaceChild(strip, placeholder);
  delete strip._groupPlaceholder;
  updateGroupLabel(group);
}

function regroupToolStrip(strip) {
  if (strip.closest('.block-group')) {
    updateGroupLabel(strip.closest('.block-group'));
  } else {
    tryGroupBlock(strip);
  }
}

/** Creates the strip in "using" state and appends it to the current assistant row. */
export function createToolStrip(toolName, displayName = '') {
  const row = prepareAssistantRow();
  const builtin = getBuiltinToolHeader(toolName, {}, 'queued');
  const strip = createElement('div', { className: `tool-strip tool-strip-using${builtin ? ' native-tool' : ''}` });
  strip.dataset.toolName = toolName;
  const usingLabel = builtin?.label || getToolUsingLabel(toolName) || displayName || toolName;
  strip.dataset.displayName = usingLabel;
  strip.innerHTML = `
    <span class="tool-icon" aria-hidden="true">${getToolIconSvg(toolName)}</span>
    <span class="tui-name">${escapeHtml(usingLabel)}</span>
    ${renderBuiltinHeaderDetails(builtin)}`;
  row.appendChild(strip);
  tryGroupBlock(strip);
  setWorkLogProcessing(true);
  scrollToBottom();
  return strip;
}

/** Show an approval decision; return a disposer for navigation/result/stop. */
export function toolStripSetApproval(strip, name, args, onDecision) {
  const hasArgs = Object.keys(args).length > 0;
  const displayName = getToolDisplayLabel(name, args);
  strip.dataset.toolName = name;
  strip.dataset.displayName = displayName;

  strip.className = 'tool-strip tool-strip-approval tc-item open';
  strip.innerHTML = `
    <div class="tc-item-row">
      <button class="tc-item-header">
        <span class="tc-item-chevron">${ICONS.chevronDown}</span>
        <span class="tool-icon">${getToolIconSvg(name)}</span>
        <span class="tc-item-name">${escapeHtml(displayName)}</span>
        ${!hasArgs ? '<span class="tc-item-noargs">no arguments</span>' : ''}
      </button>
      <span class="tc-actions">
        <button class="tc-allow">${ICONS.check} allow</button>
        <button class="tc-deny">${ICONS.close} deny</button>
      </span>
      <span class="tc-status" aria-live="polite"></span>
    </div>
    ${hasArgs ? `<div class="tc-item-args" style="display:block">${formatArgsHtml(args)}</div>` : ''}`;

  if (hasArgs) {
    attachCollapsible(strip, {
      headerSelector: '.tc-item-header',
      bodySelector: '.tc-item-args',
      chevronSelector: '.tc-item-chevron',
    });
  }

  popApprovalOutOfGroup(strip);

  let settled = false;
  const decide = allowed => {
    if (settled) return;
    settled = true;

    strip.querySelectorAll('.tc-allow, .tc-deny').forEach(btn => {
      btn.disabled = true;
      setVisible(btn, false);
    });
    const status = strip.querySelector('.tc-status');
    if (status) {
      status.className = `tc-status ${allowed ? 'allowed' : 'denied'}`;
      status.innerHTML = allowed ? `${ICONS.check} allowed` : `${ICONS.close} denied`;
    }

    onDecision(allowed);
  };

  strip.querySelector('.tc-allow')?.addEventListener('click', () => decide(true));
  strip.querySelector('.tc-deny')?.addEventListener('click',  () => decide(false));
  scrollToBottom();
  return () => { settled = true; };
}

/** Morphs strip from approval → running state. */
export function toolStripSetRunning(strip, args = {}) {
  restorePoppedApproval(strip);
  const name = strip.dataset.toolName || '';
  const builtin = getBuiltinToolHeader(name, args, 'running');
  const displayName = builtin?.label || getToolDisplayLabel(name, args);
  const title = builtin?.title || displayName;
  strip.dataset.displayName = builtin?.activity || displayName;
  const hasArgs = Object.keys(args).length > 0;
  strip.className = `tool-strip tool-strip-running${builtin ? ' native-tool' : ''}`;
  const rowTag = hasArgs ? 'button' : 'div';
  strip.innerHTML = `
    <${rowTag} class="tool-strip-running-row" ${hasArgs ? 'type="button"' : ''} title="${escapeHtml(title)}">
      <span class="tool-icon" aria-hidden="true">${getToolIconSvg(name)}</span>
      <span class="tui-name">${escapeHtml(displayName)}</span>
      ${renderBuiltinHeaderDetails(builtin)}
      ${hasArgs ? `<span class="tr-chevron" aria-hidden="true">${ICONS.chevronRight}</span>` : ''}
    </${rowTag}>
    ${hasArgs ? `<div class="tc-item-args" ${builtin ? 'tabindex="0" role="region" aria-label="Tool request"' : ''} style="display:none">${renderRunningArgs(name, args)}</div>` : ''}`;

  if (hasArgs) {
    attachCollapsible(strip, {
      headerSelector: '.tool-strip-running-row',
      bodySelector: '.tc-item-args',
      chevronSelector: '.tr-chevron',
      markManualToggle: Boolean(builtin),
    });
  } else if (!builtin) {
    strip.insertAdjacentHTML('beforeend', '<div class="activity-pending">Waiting for the tool to respond…</div>');
  }
  updateGroupLabel(strip.closest('.block-group'));
  scrollToBottom();
}

export function toolStripFinalize(strip, toolName, args, result, displayName = '') {
  restorePoppedApproval(strip);
  applyToolResultStrip(strip, toolName, args, result, displayName);
  regroupToolStrip(strip);
  scrollToBottom();
}

/** Appends a finalized tool result to the current assistant row (history replay). */
export function appendToolResultInline(toolName, args, result, displayName = '', logIndex = -1) {
  const row = prepareAssistantRow();
  const strip = createElement('div');
  if (logIndex >= 0) strip.dataset.logIndex = String(logIndex);
  applyToolResultStrip(strip, toolName, args, result, displayName);
  row.appendChild(strip);
  regroupToolStrip(strip);
  scrollToBottom();
}
