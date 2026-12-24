import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {describe, it} from 'node:test';
import {fileURLToPath} from 'node:url';

import enMessages from './locales/en.json' with {type: 'json'};
import zhCnMessages from './locales/zh-CN.json' with {type: 'json'};
import {
  getExtLocale,
  normalizeExtLocale,
  resolveExtLocale,
  setExtLocale,
  t,
} from './index.ts';

const EXT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

function extractPlaceholders(text: string): string[] {
  const matches = text.match(/\{([a-zA-Z0-9_]+)\}/g) ?? [];
  return [...new Set(matches)].sort();
}

function readJson<T>(filePath: string): T {
  return JSON.parse(fs.readFileSync(filePath, 'utf8')) as T;
}

describe('ide-extension NLS manifests', () => {
  it('keeps identical key sets across package.nls.json and package.nls.zh-cn.json', () => {
    const nlsEn = readJson<Record<string, string>>(path.join(EXT_ROOT, 'package.nls.json'));
    const nlsZh = readJson<Record<string, string>>(path.join(EXT_ROOT, 'package.nls.zh-cn.json'));
    const enKeys = Object.keys(nlsEn).sort();
    const zhKeys = Object.keys(nlsZh).sort();
    assert.deepEqual(enKeys, zhKeys);
    assert.ok(enKeys.length > 0);
    for (const key of enKeys) {
      assert.ok(nlsEn[key]?.trim(), `package.nls.json missing value for ${key}`);
      assert.ok(nlsZh[key]?.trim(), `package.nls.zh-cn.json missing value for ${key}`);
    }
  });

  it('references valid NLS placeholders from package.json description, commands, and settings', () => {
    const pkg = readJson<{
      description: string;
      contributes: {
        commands: Array<{command: string; title: string}>;
        configuration: {properties: Record<string, {description: string}>};
      };
    }>(path.join(EXT_ROOT, 'package.json'));
    const nlsEn = readJson<Record<string, string>>(path.join(EXT_ROOT, 'package.nls.json'));
    const nlsKeys = new Set(Object.keys(nlsEn));

    const referenced: string[] = [
      pkg.description,
      ...pkg.contributes.commands.map((cmd) => cmd.title),
      ...Object.values(pkg.contributes.configuration.properties).map((prop) => prop.description),
    ];

    assert.equal(pkg.contributes.commands.length, 3);
    assert.equal(Object.keys(pkg.contributes.configuration.properties).length, 6);

    const usedKeys = new Set<string>();
    for (const raw of referenced) {
      const match = /^%([^%]+)%$/.exec(raw);
      assert.ok(match?.[1], `expected %key% NLS placeholder, got: ${raw}`);
      const key = match[1];
      assert.ok(nlsKeys.has(key), `NLS key not found: ${key}`);
      usedKeys.add(key);
    }
    assert.deepEqual([...usedKeys].sort(), [...nlsKeys].sort());
  });
});

describe('ide-extension runtime i18n', () => {
  it('keeps identical keys and {var} placeholders across en.json and zh-CN.json', () => {
    const enKeys = Object.keys(enMessages).sort();
    const zhKeys = Object.keys(zhCnMessages).sort();
    assert.deepEqual(enKeys, zhKeys);
    assert.ok(enKeys.length > 0);
    for (const key of enKeys) {
      const enVal = enMessages[key as keyof typeof enMessages];
      const zhVal = zhCnMessages[key as keyof typeof zhCnMessages];
      assert.ok(enVal.trim(), `en.json missing value for ${key}`);
      assert.ok(zhVal.trim(), `zh-CN.json missing value for ${key}`);
      assert.deepEqual(
        extractPlaceholders(enVal),
        extractPlaceholders(zhVal),
        `placeholder mismatch for key: ${key}`,
      );
    }
  });

  it('normalizes language tags consistently', () => {
    assert.equal(normalizeExtLocale('zh'), 'zh-CN');
    assert.equal(normalizeExtLocale('zh-cn'), 'zh-CN');
    assert.equal(normalizeExtLocale('zh_CN'), 'zh-CN');
    assert.equal(normalizeExtLocale('zh-Hant-TW'), 'zh-CN');
    assert.equal(normalizeExtLocale('en'), 'en');
    assert.equal(normalizeExtLocale('en-US'), 'en');
    assert.equal(normalizeExtLocale('en_GB'), 'en');
    assert.equal(normalizeExtLocale('fr-FR'), null);
    assert.equal(normalizeExtLocale(''), null);
    assert.equal(normalizeExtLocale(null), null);
    assert.equal(normalizeExtLocale(undefined), null);
  });

  it('resolves explicit configLang over vscodeLang and falls back to en', () => {
    assert.equal(resolveExtLocale('zh-CN', 'en-US'), 'zh-CN');
    assert.equal(resolveExtLocale('en', 'zh-CN'), 'en');
    assert.equal(resolveExtLocale('zh_CN', 'en'), 'zh-CN');
    assert.equal(resolveExtLocale('auto', 'zh-cn'), 'zh-CN');
    assert.equal(resolveExtLocale('auto', 'zh_TW'), 'zh-CN');
    assert.equal(resolveExtLocale('auto', 'en-US'), 'en');
    assert.equal(resolveExtLocale('auto', 'ja-JP'), 'en');
    assert.equal(resolveExtLocale(null, 'zh-CN'), 'zh-CN');
    assert.equal(resolveExtLocale(undefined, undefined), 'en');
    assert.equal(resolveExtLocale('fr-FR', 'zh-CN'), 'zh-CN');
  });

  it('switches locales and interpolates {var} placeholders via t()', () => {
    assert.equal(setExtLocale('zh-CN'), 'zh-CN');
    assert.equal(getExtLocale(), 'zh-CN');
    assert.equal(t('statusBar.idle.empty'), '暂无调度任务，点击打开监控面板');
    assert.equal(t('statusBar.origin.unknown'), '[未识别客户端]');
    assert.equal(
      t('panel.openFile.notFound', {path: '/tmp/a.ts'}),
      '文件不存在（可能位于已清理的 worktree 中）: /tmp/a.ts',
    );
    assert.equal(
      t('statusBar.error.checkSettings', {error: 'python missing'}),
      'python missing\n请检查 castrun.repoPath / pythonPath 设置',
    );
    assert.equal(t('bridgeClient.error.timeout'), '请求超时');

    assert.equal(setExtLocale('en'), 'en');
    assert.equal(getExtLocale(), 'en');
    assert.equal(t('statusBar.idle.empty'), 'No dispatch runs yet, click to open Monitor');
    assert.equal(t('statusBar.origin.unknown'), '[Unknown Client]');
    assert.equal(
      t('panel.openFile.notFound', {path: '/tmp/a.ts'}),
      'File does not exist (it may have been in a cleaned-up worktree): /tmp/a.ts',
    );
    assert.equal(
      t('statusBar.error.checkSettings', {error: 'python missing'}),
      'python missing\nPlease check castrun.repoPath / pythonPath settings',
    );
    assert.equal(t('bridgeClient.error.timeout'), 'Request timed out');
  });
});
