// Chat edit flow — edit/resend and regenerate assistant turns.

import { state } from './state.js';
import { renderAllMessages } from './renderer.js';
import { attachBranch, captureSuffix, syncVisibleBranches } from './chat_branches.js';
import { assistantTurnStartIndex, branchHostIndex, canHostAssistantBranch, userMessageIndex } from './chat_log_utils.js';

async function runBranchTurn(kind, logStart, messageStart, logIndex, userTurn, deps) {
  const turn = deps.createTurnContext(state.convId);
  syncVisibleBranches(turn);
  const oldHost = turn.displayLog[logIndex];
  const existingBranch = oldHost.branch?.kind === kind ? oldHost.branch : null;
  const oldSegment = captureSuffix(turn, logStart, messageStart, logIndex);
  const originalMessages = turn.messages;
  const originalLog = turn.displayLog;
  turn.messages = originalMessages.slice(0, messageStart);
  turn.displayLog = originalLog.slice(0, logStart);
  if (userTurn) {
    turn.messages.push(userTurn.message);
    turn.displayLog.push(userTurn.entry);
  }

  deps.syncVisibleTurn(turn);
  renderAllMessages(turn.displayLog);

  await deps.runAssistantTurnAndPersist(turn, async completed => {
    if (!completed || !attachBranch(turn, kind, logStart, messageStart, oldSegment, existingBranch)) {
      turn.messages = originalMessages;
      turn.displayLog = originalLog;
    }
    syncVisibleBranches(turn);
    deps.syncVisibleTurn(turn);
    if (deps.isTurnVisible(turn)) renderAllMessages(turn.displayLog);
    if (completed) await deps.persistTurnConversation(turn);
  });
}

export async function editAndResend(logIndex, newText, attachments, deps) {
  if (state.isStreaming || !state.convId) return;

  const messagesIndex = userMessageIndex(logIndex, state.displayLog, state.messages);
  if (messagesIndex < 0) return;

  const textToSend = newText.trim();
  if (!textToSend && !attachments.length) return;

  const workspaceAttachments = attachments.filter(entry => entry.path);
  const refs = attachments.filter(entry => entry.kind === 'image').map(entry => entry.ref);

  let apiContent;
  if (refs.length) {
    apiContent = [];
    if (textToSend) apiContent.push({ type: 'text', text: textToSend });
    refs.forEach(ref => apiContent.push({ type: 'image_ref', ref }));
  } else {
    apiContent = textToSend;
  }

  const displayContent = attachments.length ? { text: textToSend, attachments } : textToSend;

  await runBranchTurn('user', logIndex, messagesIndex, logIndex, {
    message: { role: 'user', content: apiContent, attachments: workspaceAttachments },
    entry: { type: 'message', role: 'user', content: displayContent },
  }, deps);
}

// ── Regenerate ────────────────────────────────────────────────────────────────

export async function regenerateFrom(logIndex, deps) {
  if (state.isStreaming || !state.convId || !canHostAssistantBranch(state.displayLog[logIndex])) return;

  const turnStart = assistantTurnStartIndex(logIndex, state.displayLog);
  const userIndex = userMessageIndex(turnStart - 1, state.displayLog, state.messages);
  if (userIndex < 0) return;

  const hostIndex = turnStart + branchHostIndex(state.displayLog.slice(turnStart), 'assistant');
  await runBranchTurn('assistant', turnStart, userIndex + 1, hostIndex, null, deps);
}
