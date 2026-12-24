import type {MonitorHostBridge} from './bridge.ts';
import {t} from './i18n/index.ts';

const copyStore = new Map<string, string>();
const textToId = new Map<string, string>();

function fnv1aHex(input: string): string {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, '0');
}

export function registerCopyText(text: string): string {
  const existing = textToId.get(text);
  if (existing && copyStore.has(existing)) {
    return existing;
  }
  const baseId = `cp-${fnv1aHex(text)}-${text.length.toString(36)}`;
  let id = baseId;
  let suffix = 1;
  while (copyStore.has(id) && copyStore.get(id) !== text) {
    id = `${baseId}-${suffix++}`;
  }
  copyStore.set(id, text);
  textToId.set(text, id);
  return id;
}

export function getCopyText(id: string): string | undefined {
  return copyStore.get(id);
}

export function clearCopyStore(): void {
  copyStore.clear();
  textToId.clear();
}

export async function copyTextToClipboard(
  text: string,
  bridge?: Pick<MonitorHostBridge, 'copyText'>,
): Promise<{ok: boolean; message?: string}> {
  if (bridge?.copyText) {
    try {
      const res = await bridge.copyText(text);
      if (res?.ok) {
        return res;
      }
    } catch {
      // Fall through to browser clipboard APIs.
    }
  }

  if (
    typeof navigator !== 'undefined' &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  ) {
    try {
      await navigator.clipboard.writeText(text);
      return {ok: true};
    } catch {
      // Fall through to execCommand fallback.
    }
  }

  if (
    typeof document !== 'undefined' &&
    document.body &&
    typeof document.createElement === 'function' &&
    typeof document.execCommand === 'function'
  ) {
    let textarea: HTMLTextAreaElement | null = null;
    try {
      textarea = document.createElement('textarea');
      textarea.value = text;
      textarea.setAttribute('readonly', '');
      textarea.style.position = 'fixed';
      textarea.style.top = '-9999px';
      textarea.style.left = '-9999px';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.focus();
      textarea.select();
      if (document.execCommand('copy')) {
        return {ok: true};
      }
    } catch {
      // Ignore and report unsupported below.
    } finally {
      if (textarea?.parentNode) {
        textarea.parentNode.removeChild(textarea);
      }
    }
  }

  return {ok: false, message: t('clipboard.unsupported')};
}
