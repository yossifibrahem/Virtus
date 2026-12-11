// Attachment card rendering and multi-part content helpers.

import { createAttachmentCard } from './attachment_card.js';
import { createElement } from './dom.js';
import { applyMarkdown } from './markdown.js';

export function normalizeContentAttachments(content = {}) {
  return Array.isArray(content?.attachments) ? content.attachments.filter(entry => entry?.kind) : [];
}

export function createAttachmentsGrid(content, { className = '', edit = false } = {}) {
  const attachments = normalizeContentAttachments(content);
  if (!attachments.length) return null;

  const classes = ['msg-attachments-grid'];
  if (className) classes.push(className);

  const attachmentsWrap = createElement('div', { className: classes.join(' ') });
  attachments.forEach(attachment => attachmentsWrap.appendChild(renderAttachmentCard(attachment, { edit })));
  return attachmentsWrap;
}

function renderAttachmentCard(attachment, { edit }) {
  const card = createAttachmentCard(attachment, { edit });
  if (attachment.kind === 'image') {
    card.title = attachment.name ? `Open ${attachment.name}` : 'Open image';
    card.addEventListener('click', () => {
      if (attachment.url) window.open(attachment.url, '_blank');
    });
  }
  return card;
}

export function getRawText(content) {
  return typeof content === 'string' ? content : content?.text || '';
}

export function appendContentParts(contentEl, content, { includeAttachments = true } = {}) {
  if (Array.isArray(content?.attachments)) {
    const attachmentsWrap = includeAttachments ? createAttachmentsGrid(content) : null;
    if (attachmentsWrap) contentEl.appendChild(attachmentsWrap);

    if (content.text) {
      const textChunk = createElement('div');
      applyMarkdown(textChunk, content.text);
      contentEl.appendChild(textChunk);
    }
    return;
  }

  if (typeof content === 'string') applyMarkdown(contentEl, content);
}
