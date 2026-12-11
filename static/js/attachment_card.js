import { createElement } from './dom.js';
import { ICONS } from './icons.js';

export function createAttachmentCard(attachment, { edit = false, onOpen } = {}) {
  const isImage = attachment.kind === 'image';
  const kind = isImage ? 'image' : 'file';
  const name = String(attachment.name || kind);
  const attrs = { title: name };
  if (!isImage && attachment.path) attrs.title += `\nAvailable to tools at ${attachment.path}`;
  if (onOpen) {
    attrs.type = 'button';
    if (isImage) {
      attrs.title = `Open ${name}`;
      attrs['aria-label'] = attrs.title;
      attrs['aria-haspopup'] = 'dialog';
    } else {
      attrs['aria-label'] = `Open ${name} in file panel`;
      attrs['aria-controls'] = 'file-preview';
    }
  }

  const card = createElement(onOpen ? 'button' : 'div', {
    className: `attachment-card attachment-card--${kind}${edit ? ` msg-edit-${kind}-card` : ''}`,
    attrs,
  });
  if (onOpen) card.addEventListener('click', () => onOpen(attachment));
  if (isImage) {
    card.appendChild(createElement('img', {
      className: `attachment-card-thumb${edit ? ' msg-edit-image-thumb' : ''}`,
      attrs: { alt: name, src: attachment.url || '' },
    }));
    return card;
  }

  card.innerHTML = ICONS.file;
  card.appendChild(createFileLabel(name));
  return card;
}

function createFileLabel(name) {
  const separator = name.lastIndexOf('.');
  const extension = separator > 0 ? name.slice(separator + 1).trim() : '';
  const label = createElement('span', { className: 'attachment-card-label' });
  label.appendChild(createElement('span', {
    className: 'attachment-card-name',
    text: extension ? name.slice(0, separator) : name,
  }));
  label.appendChild(createElement('span', {
    className: 'attachment-card-type',
    text: extension ? extension.toUpperCase() : 'FILE',
  }));
  return label;
}
