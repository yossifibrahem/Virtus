import { createElement } from './dom.js';
import { ICONS } from './icons.js';

export function createAttachmentCard(attachment, { edit = false } = {}) {
  if (attachment.kind === 'image') {
    const name = attachment.name || 'image';
    const card = createElement('div', {
      className: `attachment-card attachment-card--image${edit ? ' msg-edit-image-card' : ''}`,
      attrs: { title: name },
    });
    const thumbnail = createElement('img', {
      className: `attachment-card-thumb${edit ? ' msg-edit-image-thumb' : ''}`,
      attrs: { alt: name, src: attachment.url || '' },
    });
    card.appendChild(thumbnail);
    return card;
  }

  const name = String(attachment.name || 'file');
  const separator = name.lastIndexOf('.');
  const extension = separator > 0 ? name.slice(separator + 1).trim() : '';
  const title = attachment.path ? `${name}\nAvailable to tools at ${attachment.path}` : name;
  const card = createElement('div', {
    className: `attachment-card attachment-card--file${edit ? ' msg-edit-file-card' : ''}`,
    html: ICONS.file,
    attrs: { title },
  });
  const label = createElement('div', { className: 'attachment-card-label' });
  label.appendChild(createElement('span', {
    className: 'attachment-card-name',
    text: extension ? name.slice(0, separator) : name,
  }));
  label.appendChild(createElement('span', {
    className: 'attachment-card-type',
    text: extension ? extension.toUpperCase() : 'FILE',
  }));
  card.appendChild(label);
  return card;
}
