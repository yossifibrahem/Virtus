// Attachment card rendering and multi-part content helpers.

import { createAttachmentCard } from './attachment_card.js';
import { createElement } from './dom.js';
import { applyMarkdown } from './markdown.js';
import { openModal } from './ui.js';

export function normalizeContentAttachments(content = {}) {
  return Array.isArray(content?.attachments) ? content.attachments.filter(entry => entry?.kind) : [];
}

export function createAttachmentsGrid(content, { className = '', edit = false } = {}) {
  const attachments = normalizeContentAttachments(content);
  if (!attachments.length) return null;

  const classes = ['msg-attachments-grid'];
  if (className) classes.push(className);

  const attachmentsWrap = createElement('div', { className: classes.join(' ') });
  attachments.forEach(attachment => {
    const onOpen = attachment.kind === 'image'
      ? attachment.url && openImagePreview
      : attachment.path && openFilePreview;
    attachmentsWrap.appendChild(createAttachmentCard(attachment, { edit, onOpen }));
  });
  return attachmentsWrap;
}

function openImagePreview(attachment) {
  const name = attachment.name || 'Image attachment';
  const image = document.getElementById('attachment-image-preview');
  document.getElementById('attachment-image-title').textContent = name;
  image.alt = name;
  image.src = attachment.url;
  openModal('attachment-image-modal');
}

function openFilePreview({ path }) {
  document.dispatchEvent(new CustomEvent('virtus:open-workspace-file', { detail: { path } }));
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
