import i18next, {type Resource} from 'i18next';
import enMessages from './locales/en.json' with {type: 'json'};
import zhCnMessages from './locales/zh-CN.json' with {type: 'json'};

export type UiLocale = 'zh-CN' | 'en';
export type LanguageSetting = 'auto' | UiLocale;

const RESOURCES: Resource = {
  'zh-CN': {translation: zhCnMessages},
  en: {translation: enMessages},
};

const BUILTIN_ROLE_DEFAULT_LABELS: Record<string, readonly string[]> = {
  scout: ['代码摸底员', '摸底员', 'Scout', 'Codebase Scout'],
  planner: ['技术架构师', '架构师', 'Architect', 'Planner'],
  builder: ['一线搬砖侠', '搬砖侠', 'Builder'],
  qa: ['找茬测开', '测开', 'QA', 'QA Engineer'],
  chief: ['救火大队长', '大队长', 'Chief', 'Chief Engineer'],
  reviewer: ['终审主程', '主程', 'Reviewer', 'Code Reviewer'],
};

const BUILTIN_ROLE_NORMALIZED_SETS: Record<string, Set<string>> = Object.fromEntries(
  Object.entries(BUILTIN_ROLE_DEFAULT_LABELS).map(([role, labels]) => [
    role,
    new Set(labels.map((label) => label.trim().toLowerCase())),
  ]),
);

export function normalizeUiLocale(raw: string | null | undefined): UiLocale | null {
  if (typeof raw !== 'string') return null;
  const cleaned = raw.trim().toLowerCase().replace(/_/g, '-');
  if (!cleaned) return null;
  if (cleaned.startsWith('zh')) return 'zh-CN';
  if (cleaned.startsWith('en')) return 'en';
  return null;
}

export function resolveUiLocale(
  setting: LanguageSetting | string | null | undefined,
  hostLocale?: string | null,
): UiLocale {
  if (setting !== 'auto') {
    const explicit = normalizeUiLocale(setting);
    if (explicit) return explicit;
  }

  const navLocale =
    globalThis.navigator?.languages?.[0] ?? globalThis.navigator?.language ?? null;
  const candidate =
    typeof hostLocale === 'string' && hostLocale.trim() ? hostLocale : navLocale;

  return normalizeUiLocale(candidate) === 'zh-CN' ? 'zh-CN' : 'en';
}

export function initUiI18n(initialLocale?: UiLocale): UiLocale {
  const lng = normalizeUiLocale(initialLocale) ?? resolveUiLocale('auto');
  void i18next.init({
    lng,
    fallbackLng: ['zh-CN', 'en'],
    resources: RESOURCES,
    interpolation: {escapeValue: false},
    keySeparator: false,
    nsSeparator: false,
    initAsync: false,
  });
  return lng;
}

export function setUiLocale(locale: UiLocale, doc?: Document | null): UiLocale {
  const target: UiLocale = normalizeUiLocale(locale) ?? 'en';
  if (!i18next.isInitialized) {
    initUiI18n(target);
  } else {
    void i18next.changeLanguage(target);
  }
  if (doc !== null) {
    const targetDoc = doc ?? (typeof document !== 'undefined' ? document : null);
    targetDoc?.documentElement?.setAttribute('lang', target);
  }
  return target;
}

export function getUiLocale(): UiLocale {
  if (!i18next.isInitialized) {
    return initUiI18n();
  }
  return normalizeUiLocale(i18next.resolvedLanguage ?? i18next.language) ?? 'en';
}

export function t(key: string, params?: Record<string, unknown>): string {
  if (!i18next.isInitialized) {
    initUiI18n();
  }
  return String(i18next.t(key, params ?? {}));
}

export function resolveBuiltinRoleLabel(
  role: string | null | undefined,
  rawLabel: string | null | undefined,
): string {
  const rawRole = typeof role === 'string' ? role.trim() : '';
  const normRole = rawRole.toLowerCase();
  const trimmedLabel = typeof rawLabel === 'string' ? rawLabel.trim() : '';
  const defaultSet = BUILTIN_ROLE_NORMALIZED_SETS[normRole];

  if (defaultSet) {
    if (!trimmedLabel || defaultSet.has(trimmedLabel.toLowerCase())) {
      return t(`role.${normRole}`);
    }
    return trimmedLabel;
  }

  return trimmedLabel || rawRole;
}
