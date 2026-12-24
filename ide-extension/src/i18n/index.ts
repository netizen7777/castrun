import i18next, {type Resource} from 'i18next';
import enMessages from './locales/en.json' with {type: 'json'};
import zhCnMessages from './locales/zh-CN.json' with {type: 'json'};

export type ExtLocale = 'zh-CN' | 'en';

const RESOURCES: Resource = {
  'zh-CN': {translation: zhCnMessages},
  en: {translation: enMessages},
};

const instance = i18next.createInstance();

function initInstance(initialLocale?: ExtLocale): ExtLocale {
  const target: ExtLocale = normalizeExtLocale(initialLocale) ?? 'zh-CN';
  void instance.init({
    lng: target,
    fallbackLng: ['zh-CN', 'en'],
    resources: RESOURCES,
    interpolation: {
      prefix: '{',
      suffix: '}',
      escapeValue: false,
    },
    keySeparator: false,
    nsSeparator: false,
    initAsync: false,
  });
  return target;
}

export function normalizeExtLocale(raw: string | null | undefined): ExtLocale | null {
  if (typeof raw !== 'string') return null;
  const cleaned = raw.trim().toLowerCase().replace(/_/g, '-');
  if (!cleaned) return null;
  if (cleaned.startsWith('zh')) return 'zh-CN';
  if (cleaned.startsWith('en')) return 'en';
  return null;
}

export function resolveExtLocale(
  configLang: string | null | undefined,
  vscodeLang?: string | null,
): ExtLocale {
  if (typeof configLang === 'string' && configLang.trim().toLowerCase() !== 'auto') {
    const explicit = normalizeExtLocale(configLang);
    if (explicit) return explicit;
  }
  return normalizeExtLocale(vscodeLang) === 'zh-CN' ? 'zh-CN' : 'en';
}

export function setExtLocale(locale: ExtLocale): ExtLocale {
  const target: ExtLocale = normalizeExtLocale(locale) ?? 'en';
  if (!instance.isInitialized) {
    return initInstance(target);
  }
  void instance.changeLanguage(target);
  return target;
}

export function getExtLocale(): ExtLocale {
  if (!instance.isInitialized) {
    return initInstance('zh-CN');
  }
  return normalizeExtLocale(instance.resolvedLanguage ?? instance.language) ?? 'en';
}

export function t(key: string, params?: Record<string, unknown>): string {
  if (!instance.isInitialized) {
    initInstance('zh-CN');
  }
  return String(instance.t(key, params ?? {}));
}
