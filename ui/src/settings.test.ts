import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import {parseHTML} from 'linkedom';
import {initUiI18n, setUiLocale} from './i18n/index.ts';
import {
  DEFAULT_MONITOR_CONFIG,
  SUPPORTED_OVERLAY_HOSTS,
  applyAppearanceToDocument,
  deepMergeMonitorConfig,
  normalizeMonitorConfig,
  parseOverlayAuthorizeResult,
  parseOverlayDiagnostics,
  type MonitorConfig,
  type MonitorConfigPatch,
  type OverlayDiagnostics,
  type OverlayHostId,
} from './monitor-config.ts';

initUiI18n('zh-CN');
import {
  createAdminHttpBridge,
  extractOriginFromSearch,
  withOriginParam,
} from './bridge-mcp.ts';
import {parseVsCodeHostCommand} from './bridge-vscode.ts';
import {SETTINGS_TABS, createSettingsDrawer} from './settings.ts';

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function createDom(reducedMotionMatches = false) {
  const dom = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  const win = dom.window as unknown as Record<string, unknown>;
  win.matchMedia = (query: string) => ({
    matches: query.includes('prefers-reduced-motion') ? reducedMotionMatches : false,
    media: query,
  });
  return {window: dom.window as unknown as Window, document: dom.document as unknown as Document};
}

describe('monitor-config normalization & appearance', () => {
  it('normalizes unknown keys, clamps numeric ranges, and deduplicates lists', () => {
    const normalized = normalizeMonitorConfig({
      schema_version: 99,
      unknown_top: true,
      capsule: {
        enabled: false,
        hosts: {cursor: false, bogus_host: true},
        idle_mode: 'invalid_mode',
        slots: ['alert', 'progress', 'alert', 'not_a_slot'],
        position: 'before_usage',
        click_target: 'browser',
        hide_ide_statusbar_when_mounted: true,
        hover: {
          enabled: false,
          show_mini_office: false,
          show_quick_actions: false,
          recent_runs_limit: 99,
        },
      },
      view: {
        default_scope: 'all',
        default_tab: 'diff',
        hide_thinking: true,
        diff_view_mode: 'split',
        auto_refresh: false,
        poll_interval_ms: 200,
        history_limit: 500,
        auto_open_on_new_run: true,
        open_file_column: 'active',
      },
      office: {
        open: false,
        dock: 'bottom',
        height_mode: 'custom',
        height: 40,
        scope: 'global',
        show_external: false,
        fps_mode: 'eco',
      },
      appearance: {
        theme: 'dark',
        density: 'compact',
        accent: 'emerald',
        reduced_motion: 'always',
        language: 'en',
      },
      integrations: {
        scan_external_sessions: true,
        external_max_age_seconds: 10,
        notify_on_complete: false,
        notify_on_fail: false,
        notify_sound: false,
      },
      service: {
        admin_port: 80,
        auto_patch_debug_port: true,
        authorized_hosts: ['cursor', 'vscode', 'cursor', 'fake'],
      },
    });

    assert.equal(normalized.schema_version, 1);
    assert.equal('unknown_top' in normalized, false);
    assert.equal(normalized.capsule.enabled, false);
    assert.equal(normalized.capsule.hosts.cursor, false);
    assert.equal(normalized.capsule.hosts.vscode, true);
    assert.equal(normalized.capsule.idle_mode, 'icon');
    assert.deepEqual(normalized.capsule.slots, ['alert', 'progress']);
    assert.equal(normalized.capsule.position, 'before_usage');
    assert.equal(normalized.capsule.click_target, 'browser');
    assert.equal(normalized.capsule.hide_ide_statusbar_when_mounted, true);
    assert.equal(normalized.capsule.hover.recent_runs_limit, 5);

    assert.equal(normalized.view.poll_interval_ms, 1000);
    assert.equal(normalized.view.history_limit, 200);
    assert.equal(normalized.view.open_file_column, 'active');

    assert.equal(normalized.office.height, 120);
    assert.equal(normalized.office.fps_mode, 'eco');
    assert.equal(normalized.appearance.language, 'en');

    assert.equal(normalizeMonitorConfig({}).appearance.language, 'auto');
    assert.equal(
      normalizeMonitorConfig({appearance: {language: 'zh-CN'}}).appearance.language,
      'zh-CN',
    );
    assert.equal(
      normalizeMonitorConfig({appearance: {language: 'invalid'}}).appearance.language,
      'auto',
    );

    assert.equal(normalized.integrations.external_max_age_seconds, 300);
    assert.equal(normalized.service.admin_port, 1024);
    assert.deepEqual(normalized.service.authorized_hosts, ['cursor', 'vscode']);

    const merged = deepMergeMonitorConfig(normalized, {
      view: {diff_view_mode: 'unified'},
      capsule: {hosts: {vscode: false}},
    });
    assert.equal(merged.view.diff_view_mode, 'unified');
    assert.equal(merged.view.default_tab, 'diff');
    assert.equal(merged.capsule.hosts.vscode, false);
    assert.equal(merged.capsule.hosts.cursor, false);
  });

  it('applies appearance attributes to documentElement and respects hostTheme & matchMedia', () => {
    const {document: docReduce} = createDom(true);
    docReduce.documentElement.dataset.theme = 'light';

    applyAppearanceToDocument(
      docReduce,
      {theme: 'dark', density: 'compact', accent: 'indigo', reduced_motion: 'system', language: 'auto'},
      'light',
    );
    assert.equal(docReduce.documentElement.dataset.theme, 'dark');
    assert.equal(docReduce.documentElement.dataset.density, 'compact');
    assert.equal(docReduce.documentElement.dataset.accent, 'indigo');
    assert.equal(docReduce.documentElement.dataset.reducedMotion, 'true');

    applyAppearanceToDocument(
      docReduce,
      {theme: 'host', density: 'comfortable', accent: 'rose', reduced_motion: 'never', language: 'auto'},
      'light',
    );
    assert.equal(docReduce.documentElement.dataset.theme, 'light');
    assert.equal(docReduce.documentElement.dataset.density, 'comfortable');
    assert.equal(docReduce.documentElement.dataset.accent, 'rose');
    assert.equal(docReduce.documentElement.dataset.reducedMotion, 'false');

    applyAppearanceToDocument(
      docReduce,
      {theme: 'host', density: 'standard', accent: 'host', reduced_motion: 'always', language: 'auto'},
    );
    assert.equal(docReduce.documentElement.dataset.theme, 'light');
    assert.equal(docReduce.documentElement.dataset.reducedMotion, 'true');

    const {document: docNoReduce} = createDom(false);
    applyAppearanceToDocument(
      docNoReduce,
      {theme: 'host', density: 'standard', accent: 'host', reduced_motion: 'system', language: 'auto'},
      'dark',
    );
    assert.equal(docNoReduce.documentElement.dataset.theme, 'dark');
    assert.equal(docNoReduce.documentElement.dataset.reducedMotion, 'false');
  });

  it('parses structured diagnostic hint_code/message_code fields and uses i18n fallback', () => {
    const diag = parseOverlayDiagnostics({
      hosts: [
        {
          host: 'cursor',
          status: 'port_disabled',
          hint: 'custom hint',
          hint_code: 'port_disabled',
          hint_params: {port: '9222', ignored: 123},
        },
      ],
    });
    const cursor = diag.hosts.find((h) => h.host === 'cursor');
    assert.equal(cursor?.hint_code, 'port_disabled');
    assert.deepEqual(cursor?.hint_params, {port: '9222'});

    const missing = diag.hosts.find((h) => h.host === 'vscode');
    assert.equal(missing?.hint_code, 'not_installed');
    assert.equal(missing?.hint, '未检测到宿主状态');

    const auth = parseOverlayAuthorizeResult({
      ok: true,
      host: 'cursor',
      message: 'done',
      message_code: 'patched_restart',
      message_params: {host: 'Cursor', extra: false},
    });
    assert.equal(auth.message_code, 'patched_restart');
    assert.deepEqual(auth.message_params, {host: 'Cursor'});
  });
});

describe('createSettingsDrawer (linkedom)', () => {
  it('switches across all 6 tabs and opens/closes cleanly', () => {
    const {document: doc} = createDom();
    const drawer = createSettingsDrawer({
      doc,
      onPatch: async () => {},
    });
    doc.body.appendChild(drawer.element);

    assert.equal(drawer.isOpen(), false);
    assert.equal(drawer.element.hidden, true);

    drawer.open('view');
    assert.equal(drawer.isOpen(), true);
    assert.equal(drawer.getActiveTab(), 'view');
    assert.ok(drawer.element.querySelector('[data-panel="view"]'));

    const navButtons = drawer.element.querySelectorAll('.settings-nav-item');
    assert.equal(navButtons.length, 6);

    for (const tab of SETTINGS_TABS) {
      const btn = drawer.element.querySelector(`[data-tab="${tab.id}"]`) as HTMLButtonElement;
      assert.ok(btn, `missing nav button for ${tab.id}`);
      btn.click();
      assert.equal(drawer.getActiveTab(), tab.id);
      assert.ok(drawer.element.querySelector(`[data-panel="${tab.id}"]`));
    }

    // Verify ESC closes drawer
    const escEv = new doc.defaultView!.Event('keydown', {bubbles: true});
    Object.defineProperty(escEv, 'key', {value: 'Escape'});
    doc.dispatchEvent(escEv);
    assert.equal(drawer.isOpen(), false);

    drawer.destroy();
  });

  it('debounces multiple edits within 200ms into a single onPatch and rolls back on failure', async () => {
    const {document: doc} = createDom();
    const patches: MonitorConfigPatch[] = [];
    const optimisticStates: MonitorConfig[] = [];
    const errors: string[] = [];
    let shouldFail = false;

    const drawer = createSettingsDrawer({
      doc,
      debounceMs: 200,
      onOptimisticChange: (cfg) => {
        optimisticStates.push(cfg);
      },
      onPatch: async (patch, nextCfg) => {
        patches.push(patch);
        if (shouldFail) {
          throw new Error('disk full');
        }
        return nextCfg;
      },
      onError: (msg) => {
        errors.push(msg);
      },
    });
    doc.body.appendChild(drawer.element);
    drawer.open('view');

    // First rapid edit: toggle hide_thinking
    const hideThinking = drawer.element.querySelector(
      '[data-setting-path="view.hide_thinking"]',
    ) as HTMLInputElement;
    hideThinking.checked = true;
    hideThinking.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));

    // Second rapid edit within 200ms: switch diff_view_mode to split
    const diffSelect = drawer.element.querySelector(
      '[data-setting-path="view.diff_view_mode"]',
    ) as HTMLSelectElement;
    for (const opt of Array.from(diffSelect.querySelectorAll('option'))) {
      (opt as HTMLOptionElement).selected = opt.getAttribute('value') === 'split';
    }
    diffSelect.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));

    // Optimistic updates fire immediately, PATCH has not fired yet
    assert.equal(optimisticStates.length, 2);
    assert.equal(optimisticStates[1].view.hide_thinking, true);
    assert.equal(optimisticStates[1].view.diff_view_mode, 'split');
    assert.equal(patches.length, 0);

    await sleep(100);
    assert.equal(patches.length, 0);

    await sleep(150);
    assert.equal(patches.length, 1);
    assert.deepEqual(patches[0], {
      view: {
        hide_thinking: true,
        diff_view_mode: 'split',
      },
    });

    // Now test failure rollback
    shouldFail = true;
    const autoRefresh = drawer.element.querySelector(
      '[data-setting-path="view.auto_refresh"]',
    ) as HTMLInputElement;
    assert.equal(autoRefresh.hasAttribute('checked'), true);
    autoRefresh.checked = false;
    autoRefresh.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));

    assert.equal(optimisticStates[optimisticStates.length - 1]?.view.auto_refresh, false);

    await sleep(250);
    assert.equal(patches.length, 2);
    assert.equal(errors.length, 1);
    assert.match(errors[0], /disk full/);
    // Rolled back in optimistic listener & DOM
    assert.equal(optimisticStates[optimisticStates.length - 1]?.view.auto_refresh, true);
    const rolledBackInput = drawer.element.querySelector(
      '[data-setting-path="view.auto_refresh"]',
    ) as HTMLInputElement;
    assert.equal(rolledBackInput.hasAttribute('checked'), true);

    const feedback = drawer.element.querySelector('.settings-feedback') as HTMLElement;
    assert.equal(feedback.hidden, false);
    assert.match(feedback.textContent || '', /保存失败，已回滚/);

    drawer.destroy();
  });

  it('renders 5 host cards with two-step authorization confirmation and two-step reset confirmation', async () => {
    const {document: doc} = createDom();
    const authorizedCalls: OverlayHostId[] = [];
    let resetCalls = 0;
    let refreshCalls = 0;

    const initialDiag: OverlayDiagnostics = parseOverlayDiagnostics({
      capsule_enabled: true,
      admin_port: 28891,
      daemon: {
        running: true,
        pid: 4321,
        standalone: false,
        owners: [{kind: 'mcp', pid: 1001}],
        mounted_hosts: ['antigravity_desktop'],
      },
      hosts: [
        {
          host: 'antigravity_desktop',
          label: 'Antigravity Desktop',
          origin: 'antigravity',
          status: 'connected',
          port: 9222,
          argv_path: '/Users/demo/.antigravity/argv.json',
          mounted: true,
          authorized: true,
          hint: '已连接并挂载顶部状态胶囊',
        },
        {
          host: 'cursor',
          label: 'Cursor',
          origin: 'cursor',
          status: 'port_disabled',
          port: null,
          argv_path: '/Users/demo/.cursor/argv.json',
          mounted: false,
          authorized: false,
          hint: '未开启远程调试端口',
        },
      ],
    });

    const drawer = createSettingsDrawer({
      doc,
      initialConfig: deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, {
        view: {diff_view_mode: 'split'},
      }),
      initialDiagnostics: initialDiag,
      onPatch: async (_patch, next) => next,
      onAuthorizeHost: async (host) => {
        authorizedCalls.push(host);
        return {
          ok: true,
          host,
          patched: true,
          requires_restart: true,
          message: `已为 ${host} 写入调试端口配置，请重启生效`,
        };
      },
      onRefreshDiagnostics: async () => {
        refreshCalls++;
        return initialDiag;
      },
      onReset: async () => {
        resetCalls++;
        return DEFAULT_MONITOR_CONFIG;
      },
    });
    doc.body.appendChild(drawer.element);
    drawer.open('service');

    const hostCards = drawer.element.querySelectorAll('.settings-host-card');
    assert.equal(hostCards.length, SUPPORTED_OVERLAY_HOSTS.length);

    // Step 1: Click authorize on cursor -> reveals explanation confirm box, does not call callback yet
    const authBtn = drawer.element.querySelector(
      '[data-action="request-authorize"][data-host="cursor"]',
    ) as HTMLButtonElement;
    assert.ok(authBtn);
    authBtn.click();
    assert.equal(authorizedCalls.length, 0);

    const confirmBox = drawer.element.querySelector('[data-confirm-host="cursor"]') as HTMLElement;
    assert.ok(confirmBox);
    const confirmText = confirmBox.textContent || '';
    assert.match(confirmText, /argv\.json/);
    assert.match(confirmText, /remote-debugging-port/);
    assert.match(confirmText, /app\.asar/);
    assert.match(confirmText, /重启/);

    // Cancel hides confirm box without calling authorize
    (drawer.element.querySelector('[data-action="cancel-authorize"]') as HTMLButtonElement).click();
    assert.equal(drawer.element.querySelector('[data-confirm-host="cursor"]'), null);
    assert.equal(authorizedCalls.length, 0);

    // Re-open and confirm authorize
    (
      drawer.element.querySelector('[data-action="request-authorize"][data-host="cursor"]') as HTMLButtonElement
    ).click();
    (
      drawer.element.querySelector('[data-action="confirm-authorize"][data-host="cursor"]') as HTMLButtonElement
    ).click();
    await sleep(20);
    assert.deepEqual(authorizedCalls, ['cursor']);
    assert.equal(refreshCalls, 1);

    // Step 2: Two-step reset confirmation
    const reqResetBtn = drawer.element.querySelector('[data-action="request-reset"]') as HTMLButtonElement;
    assert.ok(reqResetBtn);
    reqResetBtn.click();
    assert.equal(resetCalls, 0);
    assert.ok(drawer.element.querySelector('.settings-reset-confirm'));

    // Cancel reset
    (drawer.element.querySelector('[data-action="cancel-reset"]') as HTMLButtonElement).click();
    assert.equal(drawer.element.querySelector('.settings-reset-confirm'), null);
    assert.equal(resetCalls, 0);

    // Confirm reset
    (drawer.element.querySelector('[data-action="request-reset"]') as HTMLButtonElement).click();
    (drawer.element.querySelector('[data-action="confirm-reset"]') as HTMLButtonElement).click();
    await sleep(20);
    assert.equal(resetCalls, 1);
    assert.equal(drawer.element.querySelector('.settings-reset-confirm'), null);

    drawer.destroy();
  });

  it('renders appearance.language control and dispatches {appearance: {language}} patch', async () => {
    const {document: doc} = createDom();
    const patches: MonitorConfigPatch[] = [];
    const optimistic: MonitorConfig[] = [];

    const drawer = createSettingsDrawer({
      doc,
      debounceMs: 20,
      onOptimisticChange: (cfg) => {
        optimistic.push(cfg);
      },
      onPatch: async (patch, next) => {
        patches.push(patch);
        return next;
      },
    });
    doc.body.appendChild(drawer.element);
    drawer.open('appearance');

    const langSelect = drawer.element.querySelector(
      '[data-setting-path="appearance.language"]',
    ) as HTMLSelectElement;
    assert.ok(langSelect, 'missing appearance.language select');

    const options = Array.from(langSelect.querySelectorAll('option')).map((opt) => ({
      value: opt.getAttribute('value'),
      label: opt.textContent,
    }));
    assert.deepEqual(options, [
      {value: 'auto', label: '跟随系统 (Auto)'},
      {value: 'zh-CN', label: '简体中文'},
      {value: 'en', label: 'English'},
    ]);

    for (const opt of Array.from(langSelect.querySelectorAll('option'))) {
      (opt as HTMLOptionElement).selected = opt.getAttribute('value') === 'en';
    }
    langSelect.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));

    assert.equal(optimistic[optimistic.length - 1]?.appearance.language, 'en');
    await sleep(50);
    assert.deepEqual(patches, [{appearance: {language: 'en'}}]);

    drawer.destroy();
  });

  it('localizes settings drawer, hint_code, and message_code in en locale with safe fallbacks', async () => {
    setUiLocale('en');
    try {
      const {document: doc} = createDom();
      const diag: OverlayDiagnostics = parseOverlayDiagnostics({
        capsule_enabled: true,
        admin_port: 28891,
        daemon: {
          running: true,
          pid: 9001,
          standalone: false,
          owners: [],
          mounted_hosts: ['antigravity_desktop'],
        },
        hosts: [
          {
            host: 'antigravity_desktop',
            label: 'Antigravity Desktop',
            origin: 'antigravity',
            status: 'connected',
            port: 9222,
            argv_path: '/Users/demo/.antigravity/argv.json',
            mounted: true,
            authorized: true,
            hint: '中文旧提示不应覆盖 hint_code',
            hint_code: 'mounted',
          },
          {
            host: 'cursor',
            label: 'Cursor',
            origin: 'cursor',
            status: 'port_disabled',
            port: null,
            argv_path: '/Users/demo/.cursor/argv.json',
            mounted: false,
            authorized: false,
            hint: '中文旧提示',
            hint_code: 'port_disabled',
          },
          {
            host: 'codebuddy',
            label: 'CodeBuddy',
            origin: 'codebuddy',
            status: 'stale_port',
            port: null,
            argv_path: '/Users/demo/.codebuddy/argv.json',
            mounted: false,
            authorized: false,
            hint: 'Custom legacy fallback hint without code',
          },
          {
            host: 'antigravity_ide',
            label: 'Antigravity IDE',
            origin: 'antigravity',
            status: 'port_disabled',
            port: null,
            argv_path: '',
            mounted: false,
            authorized: false,
            hint: 'Fallback for unknown code',
            hint_code: 'future_unrecognized_code',
          },
        ],
      });

      const authResponses: Record<string, Record<string, unknown>> = {
        cursor: {
          ok: true,
          host: 'cursor',
          patched: true,
          requires_restart: true,
          message: '中文授权文案不应优先',
          message_code: 'patched_restart',
          message_params: {
            host: 'Cursor',
            key: 'remote-debugging-port',
            argv_path: '/Users/demo/.cursor/argv.json',
          },
        },
        codebuddy: {
          ok: true,
          host: 'codebuddy',
          patched: false,
          requires_restart: true,
          message: 'Plain fallback authorize message',
        },
      };

      const drawer = createSettingsDrawer({
        doc,
        initialDiagnostics: diag,
        onPatch: async (_patch, next) => next,
        onAuthorizeHost: async (host) => parseOverlayAuthorizeResult(authResponses[host], host),
      });
      doc.body.appendChild(drawer.element);

      // Appearance tab in English
      drawer.open('appearance');
      assert.equal(drawer.element.querySelector('.settings-title')?.textContent, 'Monitor Settings');
      assert.equal(drawer.element.querySelector('.settings-save-status')?.textContent, 'Auto-save');
      assert.equal(
        drawer.element.querySelector('[data-tab="appearance"]')?.textContent,
        'Appearance',
      );
      assert.equal(
        drawer.element.querySelector('[data-tab="office"]')?.textContent,
        'Pixel Office',
      );
      const langSelect = drawer.element.querySelector(
        '[data-setting-path="appearance.language"]',
      ) as HTMLSelectElement;
      const langLabels = Array.from(langSelect.querySelectorAll('option')).map(
        (opt) => opt.textContent,
      );
      assert.deepEqual(langLabels, ['Follow System (Auto)', '简体中文', 'English']);

      // Service tab: hint_code localization + fallback
      drawer.open('service');
      assert.match(
        drawer.element.querySelector('.settings-daemon-summary')?.textContent || '',
        /Daemon running \(PID 9001, 1 mounted\)/,
      );
      assert.equal(
        drawer.element.querySelector('[data-host="antigravity_desktop"] .settings-host-hint')
          ?.textContent,
        'Connected with Top-bar Capsule mounted',
      );
      assert.equal(
        drawer.element.querySelector('[data-host="cursor"] .settings-host-hint')?.textContent,
        'Remote debugging port is disabled; authorize and restart the host app',
      );
      assert.equal(
        drawer.element.querySelector('[data-host="codebuddy"] .settings-host-hint')?.textContent,
        'Custom legacy fallback hint without code',
      );
      assert.equal(
        drawer.element.querySelector('[data-host="antigravity_ide"] .settings-host-hint')
          ?.textContent,
        'Fallback for unknown code',
      );

      // Authorize with message_code -> localized English feedback
      (
        drawer.element.querySelector(
          '[data-action="request-authorize"][data-host="cursor"]',
        ) as HTMLButtonElement
      ).click();
      const confirmText =
        drawer.element.querySelector('[data-confirm-host="cursor"]')?.textContent || '';
      assert.match(confirmText, /restart the host app/i);
      (
        drawer.element.querySelector(
          '[data-action="confirm-authorize"][data-host="cursor"]',
        ) as HTMLButtonElement
      ).click();
      await sleep(20);
      assert.equal(
        drawer.element.querySelector('.settings-feedback')?.textContent,
        'Wrote remote-debugging-port for Cursor (/Users/demo/.cursor/argv.json). Restart the host app to apply.',
      );

      // Authorize without message_code -> safe fallback to res.message
      (
        drawer.element.querySelector(
          '[data-action="request-authorize"][data-host="codebuddy"]',
        ) as HTMLButtonElement
      ).click();
      (
        drawer.element.querySelector(
          '[data-action="confirm-authorize"][data-host="codebuddy"]',
        ) as HTMLButtonElement
      ).click();
      await sleep(20);
      assert.equal(
        drawer.element.querySelector('.settings-feedback')?.textContent,
        'Plain fallback authorize message',
      );

      drawer.destroy();
    } finally {
      setUiLocale('zh-CN');
    }
  });
});

describe('bridge extensions (VS Code commands & Admin HTTP origin/PATCH/SSE)', () => {
  it('parses extended VS Code host commands including focusRun.taskId, openSettings, and configUpdated', () => {
    assert.deepEqual(parseVsCodeHostCommand({type: 'focusRun', runId: 'run-1', taskId: 'task-a'}), {
      type: 'focusRun',
      runId: 'run-1',
      taskId: 'task-a',
    });
    assert.deepEqual(parseVsCodeHostCommand({type: 'focusRun', runId: 'run-2'}), {
      type: 'focusRun',
      runId: 'run-2',
    });
    assert.deepEqual(parseVsCodeHostCommand({type: 'openSettings', tab: 'service'}), {
      type: 'openSettings',
      tab: 'service',
    });
    assert.deepEqual(parseVsCodeHostCommand({type: 'openSettings'}), {
      type: 'openSettings',
    });
    const updatedCmd = parseVsCodeHostCommand({
      type: 'configUpdated',
      config: {view: {diff_view_mode: 'split'}},
    });
    assert.equal(updatedCmd?.type, 'configUpdated');
    if (updatedCmd?.type === 'configUpdated') {
      assert.equal(updatedCmd.config.view.diff_view_mode, 'split');
      assert.equal(updatedCmd.config.service.admin_port, 28891);
    }
    assert.equal(parseVsCodeHostCommand({type: 'unknown'}), null);
  });

  it('extracts and appends origin query parameter cleanly', () => {
    assert.equal(extractOriginFromSearch('?origin=cursor&run=r1'), 'cursor');
    assert.equal(extractOriginFromSearch(''), null);
    assert.equal(withOriginParam('/api/monitor/config', 'cursor'), '/api/monitor/config?origin=cursor');
    assert.equal(
      withOriginParam('/api/monitor/focus?consume=1', 'codebuddy'),
      '/api/monitor/focus?consume=1&origin=codebuddy',
    );
    assert.equal(
      withOriginParam('/api/state?origin=antigravity', 'cursor'),
      '/api/state?origin=antigravity',
    );
  });

  it('forwards origin on Admin HTTP calls, retries PATCH on 403 CSRF, and handles SSE config_updated & focus', async () => {
    const origFetch = globalThis.fetch;
    const origEventSource = globalThis.EventSource;

    const requests: Array<{url: string; method: string; csrf?: string; body?: string}> = [];
    let stateFetchCount = 0;
    let patchAttempts = 0;

    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method || 'GET';
      const headers = (init?.headers ?? {}) as Record<string, string>;
      requests.push({
        url,
        method,
        csrf: headers['X-CSRF-Token'],
        body: typeof init?.body === 'string' ? init.body : undefined,
      });

      if (url.startsWith('/api/state')) {
        stateFetchCount++;
        return new Response(
          JSON.stringify({runs: [], csrf_token: `tok-${stateFetchCount}`}),
          {status: 200, headers: {'Content-Type': 'application/json'}},
        );
      }
      if (url.startsWith('/api/monitor/config/reset')) {
        return new Response(JSON.stringify(DEFAULT_MONITOR_CONFIG), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }
      if (url.startsWith('/api/monitor/config') && method === 'PATCH') {
        patchAttempts++;
        if (patchAttempts === 1) {
          return new Response(JSON.stringify({error: 'stale csrf'}), {
            status: 403,
            headers: {'Content-Type': 'application/json'},
          });
        }
        const parsedBody = JSON.parse(String(init?.body || '{}')) as MonitorConfigPatch;
        return new Response(JSON.stringify(deepMergeMonitorConfig(DEFAULT_MONITOR_CONFIG, parsedBody)), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }
      if (url.startsWith('/api/monitor/config') && method === 'GET') {
        return new Response(JSON.stringify(DEFAULT_MONITOR_CONFIG), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }
      if (url.startsWith('/api/monitor/overlay/diagnostics')) {
        return new Response(
          JSON.stringify({capsule_enabled: true, admin_port: 28891, daemon: {running: true, pid: 99}, hosts: []}),
          {status: 200, headers: {'Content-Type': 'application/json'}},
        );
      }
      if (url.startsWith('/api/monitor/overlay/authorize')) {
        return new Response(
          JSON.stringify({ok: true, host: 'cursor', patched: true, requires_restart: true}),
          {status: 200, headers: {'Content-Type': 'application/json'}},
        );
      }
      if (url.startsWith('/api/monitor/focus')) {
        return new Response(
          JSON.stringify({
            origin: 'cursor',
            focus: {origin: 'cursor', run_id: 'r9', task_id: 't3', open_settings: true, ts: 12345},
          }),
          {status: 200, headers: {'Content-Type': 'application/json'}},
        );
      }
      return new Response(JSON.stringify({error: 'not found'}), {status: 404});
    }) as typeof fetch;

    class FakeEventSource {
      static lastInstance: FakeEventSource | null = null;
      url: string;
      listeners = new Map<string, Set<(ev: Event) => void>>();
      closed = false;
      onopen: (() => void) | null = null;
      onerror: ((err: unknown) => void) | null = null;
      constructor(url: string) {
        this.url = url;
        FakeEventSource.lastInstance = this;
      }
      addEventListener(type: string, fn: (ev: Event) => void) {
        if (!this.listeners.has(type)) this.listeners.set(type, new Set());
        this.listeners.get(type)!.add(fn);
      }
      removeEventListener(type: string, fn: (ev: Event) => void) {
        this.listeners.get(type)?.delete(fn);
      }
      emit(type: string, data: unknown) {
        const ev = {data: JSON.stringify(data)} as unknown as Event;
        for (const fn of this.listeners.get(type) ?? []) fn(ev);
      }
      close() {
        this.closed = true;
      }
    }

    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;

    try {
      const bridge = createAdminHttpBridge('cursor');

      const cfg = await bridge.getMonitorConfig!();
      assert.equal(cfg.service.admin_port, 28891);
      assert.equal(requests[0].url, '/api/monitor/config?origin=cursor');

      const patched = await bridge.updateMonitorConfig!({view: {diff_view_mode: 'split'}});
      assert.equal(patched.view.diff_view_mode, 'split');
      assert.equal(patchAttempts, 2);
      const patchReqs = requests.filter((r) => r.method === 'PATCH');
      assert.equal(patchReqs[0].csrf, 'tok-1');
      assert.equal(patchReqs[1].csrf, 'tok-2');

      const diag = await bridge.getOverlayDiagnostics!();
      assert.equal(diag.daemon.running, true);
      assert.equal(diag.hosts.length, 5);

      const authRes = await bridge.authorizeOverlayHost!('cursor');
      assert.equal(authRes.ok, true);
      assert.equal(authRes.host, 'cursor');

      const focus = await bridge.consumeMonitorFocus!();
      assert.deepEqual(focus, {
        origin: 'cursor',
        run_id: 'r9',
        task_id: 't3',
        open_settings: true,
        ts: 12345,
      });
      assert.ok(
        requests.some(
          (r) => r.method === 'POST' && r.url === '/api/monitor/focus/consume?origin=cursor',
        ),
      );

      const resetCfg = await bridge.resetMonitorConfig!();
      assert.equal(resetCfg.view.diff_view_mode, 'unified');

      // SSE events
      const seenConfigs: MonitorConfig[] = [];
      const seenFocus: Array<{run_id: string | null; open_settings: boolean}> = [];
      const unsub = bridge.subscribeEvents!({
        runId: 'r9',
        onState: () => {},
        onConfigUpdated: (c) => seenConfigs.push(c),
        onFocus: (f) => seenFocus.push({run_id: f.run_id, open_settings: f.open_settings}),
      });

      assert.ok(FakeEventSource.lastInstance);
      assert.match(FakeEventSource.lastInstance.url, /origin=cursor/);
      assert.match(FakeEventSource.lastInstance.url, /run_id=r9/);

      FakeEventSource.lastInstance.emit('config_updated', {
        config: {appearance: {density: 'compact'}},
        timestamp: 1,
      });
      FakeEventSource.lastInstance.emit('focus', {
        origin: 'cursor',
        run_id: 'r9',
        task_id: 't1',
        open_settings: false,
        ts: 222,
      });

      assert.equal(seenConfigs.length, 1);
      assert.equal(seenConfigs[0].appearance.density, 'compact');
      assert.deepEqual(seenFocus, [{run_id: 'r9', open_settings: false}]);

      unsub();
      assert.equal(FakeEventSource.lastInstance.closed, true);
    } finally {
      globalThis.fetch = origFetch;
      globalThis.EventSource = origEventSource;
    }
  });
});
