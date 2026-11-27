// Pure helpers for mapping conversation display-log entries to assistant turns,
// branch hosts, and message-array indexes. Keep DOM and state out of this file.

const ASSISTANT_ARTIFACT_TYPES = new Set(['thinking', 'tool_result', 'status']);

export function isTransientStatus(entry) {
  return entry?.type === 'status' && entry.presentation === 'toast';
}

export function isUserMessage(entry) {
  return entry?.type === 'message' && entry.role === 'user';
}

function isAssistantMessage(entry) {
  return entry?.type === 'message' && entry.role === 'assistant';
}

function hasAssistantMessageContent(entry) {
  return isAssistantMessage(entry) && String(entry.content ?? '').trim().length > 0;
}

function isAssistantArtifact(entry) {
  return Boolean(entry && ASSISTANT_ARTIFACT_TYPES.has(entry.type) && !isTransientStatus(entry) &&
    (entry.type !== 'thinking' || entry.content));
}

export function canHostAssistantBranch(entry) {
  return hasAssistantMessageContent(entry) || isAssistantArtifact(entry);
}

export function userMessageIndex(logIndex, displayLog, messages) {
  if (!isUserMessage(displayLog[logIndex])) return -1;

  // Tool calls without text exist only in the API history. User messages are
  // the shared landmarks between the two histories.
  let remaining = displayLog.slice(0, logIndex).filter(isUserMessage).length;
  for (let i = 0; i < messages.length; i++) {
    if (messages[i].role !== 'user') continue;
    if (remaining === 0) return i;
    remaining--;
  }
  return -1;
}

export function assistantTurnStartIndex(logIndex, displayLog = []) {
  const cursor = Math.min(Math.max(logIndex - 1, 0), displayLog.length - 1);
  for (let i = cursor; i >= 0; i--) {
    if (isUserMessage(displayLog[i])) return i + 1;
  }
  return 0;
}

function terminalAssistantTurnStartIndex(displayLog = []) {
  for (let i = displayLog.length - 1; i >= 0; i--) {
    if (isUserMessage(displayLog[i])) return i + 1;
  }
  return 0;
}

export function lastAssistantMessageIndex(displayLog = []) {
  const turnStart = terminalAssistantTurnStartIndex(displayLog);
  for (let i = displayLog.length - 1; i >= turnStart; i--) {
    if (hasAssistantMessageContent(displayLog[i])) return i;
  }
  return -1;
}

export function assistantFooterHostIndex(displayLog = [], turnStart = terminalAssistantTurnStartIndex(displayLog), turnEnd = displayLog.length) {
  for (let i = turnStart; i < turnEnd; i++) {
    const entry = displayLog[i];
    if (canHostAssistantBranch(entry) && entry.branch?.kind === 'assistant') return i;
  }

  for (let i = turnEnd - 1; i >= turnStart; i--) {
    if (hasAssistantMessageContent(displayLog[i])) return i;
  }

  for (let i = turnEnd - 1; i >= turnStart; i--) {
    if (canHostAssistantBranch(displayLog[i])) return i;
  }

  return -1;
}

export function branchHostIndex(segment = [], kind) {
  if (kind === 'user') return isUserMessage(segment[0]) ? 0 : -1;

  // The saved suffix may include later turns with branches of their own.
  const nextUser = segment.findIndex(isUserMessage);
  return assistantFooterHostIndex(segment, 0, nextUser < 0 ? segment.length : nextUser);
}
