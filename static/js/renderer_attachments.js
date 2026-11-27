// Attachment card rendering and multi-part content helpers.

import { createElement } from './dom.js';
import { applyMarkdown } from './markdown.js';
import { escapeHtml, formatBytes, fileExtensionLabel } from './format.js';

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

export function renderAttachmentCard(attachment, { edit = false } = {}) {
  if (attachment.kind === 'image') {
    const card = createElement('div', {
      className: `attachment-card attachment-card--image${edit ? ' msg-edit-image-card' : ''}`,
      html: `<img class="attachment-card-thumb${edit ? ' msg-edit-image-thumb' : ''}" alt="" />
             <div class="attachment-card-overlay">
               <span class="attachment-card-name"></span>
             </div>`,
    });
    const img = card.querySelector('img');
    img.src = attachment.url || '';
    img.alt = attachment.name || 'image';
    card.querySelector('.attachment-card-name').textContent = attachment.name || 'image';
    card.title = attachment.name ? `Open ${attachment.name}` : 'Open image';
    card.style.cursor = 'zoom-in';
    card.addEventListener('click', () => {
      if (attachment.url) window.open(attachment.url, '_blank');
    });
    return card;
  }

  const card = createElement('div', { className: `attachment-card attachment-card--file${edit ? ' msg-edit-file-card' : ''}` });
  card.title = attachment.path ? `Available to tools at ${attachment.path}` : '';
  const badge = fileExtensionLabel(attachment.name || 'file');
  const size = formatBytes(attachment.size || 0, { emptyZero: true });
  card.innerHTML = `
    <div class="attachment-card-body">
      <div class="attachment-card-name"></div>
      <div class="attachment-card-footer">
        <span class="attachment-card-badge">${escapeHtml(badge)}</span>
        ${size ? `<span class="attachment-card-size">${size}</span>` : ''}
      </div>
    </div>`;
  card.querySelector('.attachment-card-name').textContent = attachment.name || 'file';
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
