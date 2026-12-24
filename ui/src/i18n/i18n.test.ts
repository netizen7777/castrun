import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import {parseHTML} from 'linkedom';
import enMessages from './locales/en.json' with {type: 'json'};
import zhCnMessages from './locales/zh-CN.json' with {type: 'json'};
import {
  getUiLocale,
  initUiI18n,
  normalizeUiLocale,
  resolveBuiltinRoleLabel,
  resolveUiLocale,
  setUiLocale,
  t,
} from './index.ts';

describe('ui/src/i18n', () => {
  it('keeps identical key sets across en.json and zh-CN.json', () => {
    const enKeys = Object.keys(enMessages).sort();
    const zhKeys = Object.keys(zhCnMessages).sort();
    assert.deepEqual(enKeys, zhKeys);
    assert.ok(enKeys.length > 0);
  });

  it('normalizes language tags consistently', () => {
    assert.equal(normalizeUiLocale('zh'), 'zh-CN');
    assert.equal(normalizeUiLocale('zh-cn'), 'zh-CN');
    assert.equal(normalizeUiLocale('zh_CN'), 'zh-CN');
    assert.equal(normalizeUiLocale('zh-Hant-TW'), 'zh-CN');
    assert.equal(normalizeUiLocale('en'), 'en');
    assert.equal(normalizeUiLocale('en-US'), 'en');
    assert.equal(normalizeUiLocale('en_GB'), 'en');
    assert.equal(normalizeUiLocale('fr-FR'), null);
    assert.equal(normalizeUiLocale(''), null);
    assert.equal(normalizeUiLocale(null), null);
    assert.equal(normalizeUiLocale(undefined), null);
  });

  it('resolves explicit setting, hostLocale, navigator fallback, and defaults to en', () => {
    assert.equal(resolveUiLocale('zh-CN', 'en-US'), 'zh-CN');
    assert.equal(resolveUiLocale('en', 'zh-CN'), 'en');
    assert.equal(resolveUiLocale('auto', 'zh_CN'), 'zh-CN');
    assert.equal(resolveUiLocale('auto', 'ja-JP'), 'en');

    const origDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
    try {
      Object.defineProperty(globalThis, 'navigator', {
        value: {languages: ['zh-Hans-CN', 'en-US'], language: 'en-US'},
        configurable: true,
      });
      assert.equal(resolveUiLocale('auto'), 'zh-CN');
      assert.equal(resolveUiLocale('auto', ''), 'zh-CN');

      Object.defineProperty(globalThis, 'navigator', {
        value: {languages: ['de-DE'], language: 'de-DE'},
        configurable: true,
      });
      assert.equal(resolveUiLocale('auto'), 'en');
      assert.equal(resolveUiLocale(undefined), 'en');
    } finally {
      if (origDescriptor) {
        Object.defineProperty(globalThis, 'navigator', origDescriptor);
      } else {
        delete (globalThis as Record<string, unknown>).navigator;
      }
    }
  });

  it('initializes synchronously, interpolates params, and updates document lang', () => {
    assert.equal(initUiI18n('zh-CN'), 'zh-CN');
    assert.equal(getUiLocale(), 'zh-CN');
    assert.equal(t('common.error', {message: 'boom'}), '错误：boom');
    assert.equal(t('overlay.hint.not_installed'), '未检测到宿主状态');

    const dom = parseHTML('<!doctype html><html lang="zh-CN"><body></body></html>');
    const doc = dom.document as unknown as Document;

    assert.equal(setUiLocale('en', doc), 'en');
    assert.equal(getUiLocale(), 'en');
    assert.equal(doc.documentElement.getAttribute('lang'), 'en');
    assert.equal(t('common.error', {message: 'boom'}), 'Error: boom');
    assert.equal(t('term.office'), 'Pixel Office');

    assert.equal(setUiLocale('zh-CN', doc), 'zh-CN');
    assert.equal(doc.documentElement.getAttribute('lang'), 'zh-CN');
    assert.equal(t('term.office'), '像素办公室');
  });

  it('translates built-in role defaults while preserving custom labels', () => {
    initUiI18n('en');
    assert.equal(resolveBuiltinRoleLabel('scout', null), 'Scout');
    assert.equal(resolveBuiltinRoleLabel('planner', '技术架构师'), 'Architect');
    assert.equal(resolveBuiltinRoleLabel('builder', '搬砖侠'), 'Builder');
    assert.equal(resolveBuiltinRoleLabel('qa', 'QA Engineer'), 'QA');
    assert.equal(resolveBuiltinRoleLabel('chief', '救火大队长'), 'Chief');
    assert.equal(resolveBuiltinRoleLabel('reviewer', '终审主程'), 'Reviewer');
    assert.equal(resolveBuiltinRoleLabel('qa', '自定义测开'), '自定义测开');
    assert.equal(resolveBuiltinRoleLabel('custom-role', 'Special Ops'), 'Special Ops');
    assert.equal(resolveBuiltinRoleLabel('custom-role', null), 'custom-role');

    initUiI18n('zh-CN');
    assert.equal(resolveBuiltinRoleLabel('scout', 'Scout'), '代码摸底员');
    assert.equal(resolveBuiltinRoleLabel('planner', 'Architect'), '技术架构师');
    assert.equal(resolveBuiltinRoleLabel('builder', ''), '一线搬砖侠');
    assert.equal(resolveBuiltinRoleLabel('qa', 'QA'), '找茬测开');
    assert.equal(resolveBuiltinRoleLabel('chief', 'Chief'), '救火大队长');
    assert.equal(resolveBuiltinRoleLabel('reviewer', 'Code Reviewer'), '终审主程');
    assert.equal(resolveBuiltinRoleLabel('builder', 'My Custom Builder'), 'My Custom Builder');
  });
});
