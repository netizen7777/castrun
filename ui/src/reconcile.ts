export interface KeyedItem {
  key: string;
  hash: string;
  renderHtml: () => string;
}

/** Compute an 8-character lowercase hex FNV-1a 32-bit hash. */
export function hashString(input: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, '0');
}

function createElementFromHtml(doc: Document, html: string): HTMLElement {
  const wrapper = doc.createElement('div');
  wrapper.innerHTML = html.trim();
  const elementChildren = Array.from(wrapper.children);
  if (elementChildren.length === 1) {
    let hasNonWhitespaceText = false;
    for (const child of Array.from(wrapper.childNodes)) {
      if (child.nodeType === 3 && (child.textContent ?? '').trim() !== '') {
        hasNonWhitespaceText = true;
        break;
      }
    }
    if (!hasNonWhitespaceText) {
      return elementChildren[0] as HTMLElement;
    }
  }
  return wrapper;
}

/**
 * Reconcile keyed children in-place by data-node-key and data-render-hash.
 * Unchanged items keep their exact DOM node instance untouched; returns only
 * newly created or updated nodes so callers can hydrate them selectively.
 */
export function reconcileKeyedList(container: HTMLElement, items: KeyedItem[]): HTMLElement[] {
  const doc = container.ownerDocument;
  const existingByKey = new Map<string, HTMLElement>();
  const nextKeySet = new Set<string>();

  for (const item of items) {
    nextKeySet.add(item.key);
  }

  for (const child of Array.from(container.children)) {
    const el = child as HTMLElement;
    const key = el.getAttribute('data-node-key');
    if (!key || !nextKeySet.has(key) || existingByKey.has(key)) {
      container.removeChild(el);
    } else {
      existingByKey.set(key, el);
    }
  }

  const orderedNodes: HTMLElement[] = [];
  const changedNodes: HTMLElement[] = [];
  const seenKeys = new Set<string>();

  for (const item of items) {
    if (seenKeys.has(item.key)) continue;
    seenKeys.add(item.key);

    const existing = existingByKey.get(item.key);
    if (existing && existing.getAttribute('data-render-hash') === item.hash) {
      orderedNodes.push(existing);
      continue;
    }

    const nextEl = createElementFromHtml(doc, item.renderHtml());
    nextEl.setAttribute('data-node-key', item.key);
    nextEl.setAttribute('data-render-hash', item.hash);

    if (existing && existing.parentNode === container) {
      container.insertBefore(nextEl, existing);
      container.removeChild(existing);
    }

    orderedNodes.push(nextEl);
    changedNodes.push(nextEl);
  }

  for (let i = 0; i < orderedNodes.length; i++) {
    const desired = orderedNodes[i];
    const current = container.children[i] as HTMLElement | undefined;
    if (current !== desired) {
      container.insertBefore(desired, current ?? null);
    }
  }

  return changedNodes;
}
