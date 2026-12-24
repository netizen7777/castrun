import {esc} from './helpers.ts';
import {t} from './i18n/index.ts';

export const BOOT_SPLASH_ID = 'castrun-boot-splash';
const BOOT_SPLASH_LEAVE_FALLBACK_MS = 220;

export function renderCastRunPixelMarkSvg(size = 52): string {
  const px = Number.isFinite(size) && size > 0 ? Math.round(size) : 52;
  return `<svg class="cr-pixel-mark" width="${px}" height="${px}" viewBox="0 0 16 16" shape-rendering="crispEdges" role="img" aria-label="CastRun">
  <g class="cr-splash-frame">
    <rect x="1" y="0" width="14" height="16" fill="#1B263B"/>
    <rect x="0" y="1" width="16" height="14" fill="#1B263B"/>
    <rect x="1" y="0" width="14" height="1" fill="#364B6E"/>
    <rect x="0" y="1" width="1" height="14" fill="#364B6E"/>
    <rect x="1" y="0" width="3" height="1" fill="#4F6991"/>
    <rect x="0" y="1" width="2" height="1" fill="#4F6991"/>
    <rect x="0" y="2" width="1" height="2" fill="#4F6991"/>
    <rect x="1" y="1" width="14" height="14" fill="#101726"/>
    <rect x="1" y="1" width="1" height="1" fill="#4F6991"/>
    <rect x="14" y="14" width="1" height="1" fill="#1B263B"/>
    <rect x="2" y="3" width="1" height="1" fill="#23324D"/>
    <rect x="13" y="3" width="1" height="1" fill="#23324D"/>
  </g>
  <g class="cr-splash-core">
    <rect x="6" y="3" width="4" height="3" fill="#F59E0B"/>
    <rect x="7" y="5" width="3" height="1" fill="#D97706"/>
    <rect x="9" y="4" width="1" height="1" fill="#D97706"/>
    <rect x="9" y="5" width="1" height="1" fill="#9A3412"/>
    <rect x="6" y="3" width="3" height="1" fill="#FDE047"/>
    <rect x="6" y="4" width="2" height="1" fill="#FDE047"/>
    <rect x="7" y="3" width="1" height="2" fill="#FFFBEB"/>
  </g>
  <g class="cr-splash-bus">
    <rect x="3" y="7" width="10" height="1" fill="#64748B"/>
    <rect x="8" y="6" width="1" height="1" fill="#475569"/>
    <rect x="4" y="8" width="1" height="2" fill="#475569"/>
    <rect x="8" y="8" width="1" height="2" fill="#475569"/>
    <rect x="12" y="8" width="1" height="2" fill="#475569"/>
    <rect x="3" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="7" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="11" y="9" width="1" height="1" fill="#64748B"/>
    <rect x="3" y="7" width="1" height="2" fill="#CBD5E1"/>
    <rect x="7" y="8" width="1" height="1" fill="#CBD5E1"/>
    <rect x="11" y="7" width="1" height="2" fill="#CBD5E1"/>
    <rect x="7" y="6" width="1" height="2" fill="#F8FAFC"/>
  </g>
  <g class="cr-splash-node cr-splash-node-1">
    <rect x="3" y="10" width="2" height="2" fill="#38BDF8"/>
    <rect x="3" y="10" width="1" height="1" fill="#BAE6FD"/>
    <rect x="4" y="11" width="1" height="1" fill="#0284C7"/>
  </g>
  <g class="cr-splash-node cr-splash-node-2">
    <rect x="7" y="10" width="2" height="2" fill="#34D399"/>
    <rect x="7" y="10" width="1" height="1" fill="#A7F3D0"/>
    <rect x="8" y="11" width="1" height="1" fill="#059669"/>
  </g>
  <g class="cr-splash-node cr-splash-node-3">
    <rect x="11" y="10" width="2" height="2" fill="#A78BFA"/>
    <rect x="11" y="10" width="1" height="1" fill="#DDD6FE"/>
    <rect x="12" y="11" width="1" height="1" fill="#7C3AED"/>
  </g>
</svg>`;
}

export function renderBootSplashHtml(stageText = ''): string {
  return `<div id="${BOOT_SPLASH_ID}" class="castrun-boot-splash" role="status" aria-live="polite" aria-busy="true">
  <div class="cr-splash-card">
    <div class="cr-splash-mark">${renderCastRunPixelMarkSvg(52)}</div>
    <div class="cr-splash-title">CastRun</div>
    <div class="cr-splash-stage" data-splash-stage>${esc(stageText)}</div>
    <div class="cr-splash-error" data-splash-error hidden>
      <div class="cr-splash-error-title" data-splash-error-title></div>
      <div class="cr-splash-error-msg" data-splash-error-msg></div>
      <button class="btn btn-primary cr-splash-retry-btn" type="button" data-splash-retry></button>
    </div>
  </div>
</div>`;
}

export function renderPaneLoadingHtml(label: string): string {
  return `<div class="pane-loading-state" role="status" aria-live="polite" aria-busy="true">
  <div class="pane-loading-mark">${renderCastRunPixelMarkSvg(28)}</div>
  <div class="pane-loading-label">${esc(label)}</div>
</div>`;
}

export interface BootSplashController {
  readonly element: HTMLElement;
  setStage(text: string): void;
  setError(message: string, onRetry: () => void): void;
  dismiss(): void;
  isVisible(): boolean;
  destroy(): void;
}

function ensureSplashParts(el: HTMLElement, doc: Document): {
  stageEl: HTMLElement;
  errorBox: HTMLElement;
  errorTitleEl: HTMLElement;
  errorMsgEl: HTMLElement;
  retryBtn: HTMLButtonElement;
} {
  let card = el.querySelector<HTMLElement>('.cr-splash-card');
  if (!card) {
    el.innerHTML = `<div class="cr-splash-card">
      <div class="cr-splash-mark">${renderCastRunPixelMarkSvg(52)}</div>
      <div class="cr-splash-title">CastRun</div>
      <div class="cr-splash-stage" data-splash-stage></div>
      <div class="cr-splash-error" data-splash-error hidden>
        <div class="cr-splash-error-title" data-splash-error-title></div>
        <div class="cr-splash-error-msg" data-splash-error-msg></div>
        <button class="btn btn-primary cr-splash-retry-btn" type="button" data-splash-retry></button>
      </div>
    </div>`;
    card = el.querySelector<HTMLElement>('.cr-splash-card')!;
  }

  let stageEl = card.querySelector<HTMLElement>('[data-splash-stage], .cr-splash-stage');
  if (!stageEl) {
    stageEl = doc.createElement('div');
    stageEl.className = 'cr-splash-stage';
    stageEl.setAttribute('data-splash-stage', '');
    card.appendChild(stageEl);
  }

  let errorBox = card.querySelector<HTMLElement>('[data-splash-error], .cr-splash-error');
  if (!errorBox) {
    errorBox = doc.createElement('div');
    errorBox.className = 'cr-splash-error';
    errorBox.setAttribute('data-splash-error', '');
    errorBox.hidden = true;
    card.appendChild(errorBox);
  }

  let errorTitleEl = errorBox.querySelector<HTMLElement>('[data-splash-error-title], .cr-splash-error-title');
  if (!errorTitleEl) {
    errorTitleEl = doc.createElement('div');
    errorTitleEl.className = 'cr-splash-error-title';
    errorTitleEl.setAttribute('data-splash-error-title', '');
    errorBox.appendChild(errorTitleEl);
  }

  let errorMsgEl = errorBox.querySelector<HTMLElement>('[data-splash-error-msg], .cr-splash-error-msg');
  if (!errorMsgEl) {
    errorMsgEl = doc.createElement('div');
    errorMsgEl.className = 'cr-splash-error-msg';
    errorMsgEl.setAttribute('data-splash-error-msg', '');
    errorBox.appendChild(errorMsgEl);
  }

  let retryBtn = errorBox.querySelector<HTMLButtonElement>('[data-splash-retry]');
  if (!retryBtn) {
    retryBtn = doc.createElement('button');
    retryBtn.type = 'button';
    retryBtn.className = 'btn btn-primary cr-splash-retry-btn';
    retryBtn.setAttribute('data-splash-retry', '');
    errorBox.appendChild(retryBtn);
  }

  return {stageEl, errorBox, errorTitleEl, errorMsgEl, retryBtn};
}

export function createBootSplashController(
  rootEl: HTMLElement,
  initialStage?: string,
): BootSplashController {
  const doc = rootEl.ownerDocument ?? document;
  const existing = rootEl.querySelector<HTMLElement>(`#${BOOT_SPLASH_ID}`);

  let el: HTMLElement;
  if (existing) {
    el = existing;
    el.classList.add('castrun-boot-splash');
    el.classList.remove('is-leaving', 'is-error');
    el.setAttribute('aria-busy', 'true');
  } else {
    const tmp = doc.createElement('div');
    tmp.innerHTML = renderBootSplashHtml(initialStage ?? '');
    el = tmp.firstElementChild as HTMLElement;
    rootEl.appendChild(el);
  }

  let destroyed = false;
  let leaving = false;
  let leaveTimer: ReturnType<typeof setTimeout> | null = null;
  let onTransitionEnd: ((ev: Event) => void) | null = null;
  let currentRetryHandler: (() => void) | null = null;

  const parts = ensureSplashParts(el, doc);
  if (typeof initialStage === 'string' && initialStage.length > 0) {
    parts.stageEl.textContent = initialStage;
  }

  const clearLeaveHooks = (): void => {
    if (leaveTimer !== null) {
      clearTimeout(leaveTimer);
      leaveTimer = null;
    }
    if (onTransitionEnd) {
      el.removeEventListener('transitionend', onTransitionEnd);
      onTransitionEnd = null;
    }
  };

  const clearRetryListener = (): void => {
    if (currentRetryHandler) {
      parts.retryBtn.removeEventListener('click', currentRetryHandler);
      currentRetryHandler = null;
    }
  };

  const finalizeRemove = (): void => {
    clearLeaveHooks();
    if (el.isConnected) {
      el.remove();
    }
  };

  const setStage = (text: string): void => {
    if (destroyed) return;
    clearLeaveHooks();
    clearRetryListener();
    leaving = false;
    if (!el.isConnected && rootEl.isConnected) {
      rootEl.appendChild(el);
    }
    el.classList.remove('is-leaving', 'is-error');
    el.setAttribute('aria-busy', 'true');
    parts.errorBox.hidden = true;
    parts.stageEl.textContent = text;
  };

  const setError = (message: string, onRetry: () => void): void => {
    if (destroyed) return;
    clearLeaveHooks();
    clearRetryListener();
    leaving = false;
    if (!el.isConnected && rootEl.isConnected) {
      rootEl.appendChild(el);
    }
    el.classList.remove('is-leaving');
    el.classList.add('is-error');
    el.setAttribute('aria-busy', 'false');
    parts.errorTitleEl.textContent = t('loading.error_title');
    parts.errorMsgEl.textContent = message;
    parts.retryBtn.textContent = t('loading.retry');
    parts.errorBox.hidden = false;

    currentRetryHandler = () => {
      if (destroyed) return;
      clearRetryListener();
      el.classList.remove('is-error');
      parts.errorBox.hidden = true;
      el.setAttribute('aria-busy', 'true');
      onRetry();
    };
    parts.retryBtn.addEventListener('click', currentRetryHandler);
  };

  const dismiss = (): void => {
    if (destroyed || leaving) return;
    if (!el.isConnected) {
      leaving = true;
      return;
    }
    leaving = true;
    clearLeaveHooks();
    clearRetryListener();
    el.setAttribute('aria-busy', 'false');
    el.classList.add('is-leaving');

    onTransitionEnd = (ev: Event) => {
      if (ev.target !== el) return;
      finalizeRemove();
    };
    el.addEventListener('transitionend', onTransitionEnd);
    leaveTimer = setTimeout(finalizeRemove, BOOT_SPLASH_LEAVE_FALLBACK_MS);
  };

  const isVisible = (): boolean => {
    return !destroyed && !leaving && el.isConnected;
  };

  const destroy = (): void => {
    if (destroyed) return;
    destroyed = true;
    leaving = false;
    clearLeaveHooks();
    clearRetryListener();
    if (el.isConnected) {
      el.remove();
    }
  };

  return {
    element: el,
    setStage,
    setError,
    dismiss,
    isVisible,
    destroy,
  };
}
