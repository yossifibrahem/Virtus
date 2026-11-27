// Conversation branching helpers for regenerated assistant turns and edited user turns.

import { state } from './state.js';
import { renderAllMessages } from './renderer.js';
import { assistantTurnStartIndex, branchHostIndex, userMessageIndex } from './chat_log_utils.js';
import { createClientId } from './ids.js';

function branchStart(turn, logIndex, kind) {
  const assistant = kind === 'assistant';
  const logStart = assistant ? assistantTurnStartIndex(logIndex, turn.displayLog) : logIndex;
  const userIndex = userMessageIndex(assistant ? logStart - 1 : logStart, turn.displayLog, turn.messages);
  return { logStart, messageStart: assistant && userIndex >= 0 ? userIndex + 1 : userIndex };
}

export function captureSuffix(turn, logStart, messageStart, hostLogIndex = null) {
  const displayLog = turn.displayLog.slice(logStart);
  if (hostLogIndex !== null) {
    const relativeHostIndex = hostLogIndex - logStart;
    const { branch, ...host } = displayLog[relativeHostIndex];
    displayLog[relativeHostIndex] = host;
  }
  return { messages: structuredClone(turn.messages.slice(messageStart)), displayLog: structuredClone(displayLog) };
}

function applyBranchToTurnSuffix(turn, logStart, messageStart, branch) {
  const activeVariant = branch.variants[branch.active];
  const displaySegment = structuredClone(activeVariant.displayLog);
  const hostIndex = branchHostIndex(displaySegment, branch.kind);
  if (hostIndex < 0) return false;

  displaySegment[hostIndex].branch = branch;
  const messages = turn.messages.slice(0, messageStart).concat(structuredClone(activeVariant.messages));
  turn.displayLog = turn.displayLog.slice(0, logStart).concat(displaySegment);
  turn.messages = messages;
  return true;
}

export function syncVisibleBranches(turn = state) {
  // Update children before parents so parent suffix snapshots keep nested branch state.
  for (let logIndex = turn.displayLog.length - 1; logIndex >= 0; logIndex--) {
    const host = turn.displayLog[logIndex];
    const branch = host?.branch;
    if (!branch || !Array.isArray(branch.variants)) continue;

    const active = branch.active;
    if (!Number.isInteger(active) || !branch.variants[active]) continue;

    const { logStart, messageStart } = branchStart(turn, logIndex, branch.kind);
    if (messageStart < 0) continue;
    const variants = branch.variants.slice();
    variants[active] = captureSuffix(turn, logStart, messageStart, logIndex);
    turn.displayLog[logIndex] = { ...host, branch: { ...branch, active, variants } };
  }
}

export function attachBranch(turn, kind, logStart, messageStart, oldSegment, existingBranch) {
  const offset = branchHostIndex(turn.displayLog.slice(logStart), kind);
  if (offset < 0) return false;

  const variants = existingBranch ? existingBranch.variants.slice() : [];
  variants[existingBranch ? existingBranch.active : 0] = oldSegment;
  variants.push(captureSuffix(turn, logStart, messageStart));
  const branch = {
    id: existingBranch ? existingBranch.id : createClientId('branch'),
    kind,
    active: variants.length - 1,
    variants,
  };
  const hostIndex = logStart + offset;
  turn.displayLog[hostIndex] = { ...turn.displayLog[hostIndex], branch };
  return true;
}

export async function switchBranch(logIndex, variantIndex, persistConversationFor) {
  if (!state.convId || state.isStreaming || state.pendingHistoryReloads?.has(state.convId)) return;

  const branch = state.displayLog[logIndex]?.branch;
  if (!branch || !Array.isArray(branch.variants) || !branch.variants[branch.active]) return;
  if (!Number.isInteger(variantIndex) || !branch.variants[variantIndex] || variantIndex === branch.active) return;

  const { logStart, messageStart } = branchStart(state, logIndex, branch.kind);
  if (messageStart < 0) return;

  syncVisibleBranches();
  const nextBranch = { ...state.displayLog[logIndex].branch, active: variantIndex };
  if (!applyBranchToTurnSuffix(state, logStart, messageStart, nextBranch)) return;
  syncVisibleBranches();
  renderAllMessages(state.displayLog);

  await persistConversationFor(state.convId, { messages: state.messages, displayLog: state.displayLog });
}
