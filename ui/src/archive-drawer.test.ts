import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import {parseHTML} from 'linkedom';
import {initUiI18n, setUiLocale} from './i18n/index.ts';
import type {ArchiveEntry, ArchiveScanResult} from './bridge.ts';
import {
  ARCHIVE_BLOCK_REASON_CODES,
  createArchiveDrawer,
  formatBytes,
  openPurgeConfirmModal,
  renderArchivedOverviewCard,
  resolveBlockReasonLabel,
  type ArchivedOverviewEntry,
} from './archive-drawer.ts';

initUiI18n('en');

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function createDom() {
  const dom = parseHTML('<!doctype html><html><head></head><body><div id="root"></div></body></html>');
  return {
    window: dom.window as unknown as Window,
    document: dom.document as unknown as Document,
  };
}

function makeSampleScan(): ArchiveScanResult {
  return {
    archive_candidates: [
      {
        item_id: 'run:run-1',
        id: 'run-1',
        kind: 'run',
        origin: 'antigravity',
        run_name: 'Refactor Auth',
        status: 'completed',
        workspace: 'sample-app',
        age_days: 12,
        size_bytes: 2048,
        eligible: true,
      },
      {
        item_id: 'plan:plan-1',
        id: 'plan-1',
        kind: 'plan',
        origin: 'antigravity',
        workspace: 'sample-app',
        age_days: 20,
        size_bytes: 1024,
        eligible: true,
      },
    ],
    blocked: [
      {
        item_id: 'run:run-active',
        id: 'run-active',
        kind: 'run',
        origin: 'antigravity',
        run_name: 'Active Deploy',
        status: 'running',
        size_bytes: 4096,
        blocked_reasons: ['active_status', 'uncleaned_worktree'],
      },
      {
        item_id: 'plan:plan-ref',
        id: 'plan-ref',
        kind: 'plan',
        origin: 'antigravity',
        size_bytes: 512,
        blocked_reasons: ['referenced_by_active_run', 'within_recent_quota'],
      },
    ],
    purge_candidates: [
      {
        item_id: 'run:old-1',
        id: 'old-1',
        kind: 'run',
        origin: 'antigravity',
        run_name: 'Old Archived Run',
        archived_at: '2026-01-01T00:00:00Z',
        archive_size_bytes: 4096,
        original_size_bytes: 16384,
        pinned: false,
      },
    ],
    repo_tracked_warnings: [
      {
        path: '/Users/demo/sample-app/docs/old-plan.md',
        rel_path: 'docs/old-plan.md',
        repo_path: '/Users/demo/sample-app',
        age_days: 45,
        size_bytes: 3072,
        reason: 'git_tracked',
      },
    ],
    summary: {
      candidate_count: 2,
      reclaimable_bytes: 3072,
      purge_candidate_count: 1,
      purge_bytes: 4096,
      blocked_count: 2,
      repo_warning_count: 1,
      archived_count: 2,
      origin: 'antigravity',
    },
  };
}

function makeAllArchivedEntries(): ArchiveEntry[] {
  return [
    {
      item_id: 'run:old-1',
      id: 'old-1',
      kind: 'run',
      origin: 'antigravity',
      run_name: 'Old Archived Run',
      archived_at: '2026-01-01T00:00:00Z',
      archive_size_bytes: 4096,
      pinned: false,
    },
    {
      item_id: 'run:recent-1',
      id: 'recent-1',
      kind: 'run',
      origin: 'antigravity',
      run_name: 'Recent Archived Run',
      archived_at: '2026-12-20T00:00:00Z',
      archive_size_bytes: 2048,
      pinned: false,
    },
    {
      item_id: 'run:pinned-1',
      id: 'pinned-1',
      kind: 'run',
      origin: 'antigravity',
      run_name: 'Pinned Archived Run',
      archived_at: '2026-01-02T00:00:00Z',
      archive_size_bytes: 8192,
      pinned: true,
    },
  ];
}

describe('formatBytes & resolveBlockReasonLabel', () => {
  it('formats byte sizes into human-readable units', () => {
    assert.equal(formatBytes(0), '0 B');
    assert.equal(formatBytes(-10), '0 B');
    assert.equal(formatBytes(512), '512 B');
    assert.equal(formatBytes(1024), '1 KB');
    assert.equal(formatBytes(1536), '1.5 KB');
    assert.equal(formatBytes(1024 * 1024 * 2.5), '2.5 MB');
    assert.equal(formatBytes(1024 * 1024 * 1024 * 1.25), '1.25 GB');
  });

  it('resolves all guardrail block reason codes through i18n and falls back safely', () => {
    setUiLocale('en');
    for (const code of ARCHIVE_BLOCK_REASON_CODES) {
      const label = resolveBlockReasonLabel(code);
      assert.ok(label.length > 0, `expected non-empty label for ${code}`);
      assert.notEqual(label, `archive.block_reason.${code}`);
    }
    assert.equal(resolveBlockReasonLabel('unknown_future_code'), 'unknown_future_code');

    setUiLocale('zh-CN');
    try {
      const zhLabel = resolveBlockReasonLabel('pinned');
      assert.notEqual(zhLabel, 'archive.block_reason.pinned');
      assert.notEqual(zhLabel, 'Pinned by user');
    } finally {
      setUiLocale('en');
    }
  });
});

describe('renderArchivedOverviewCard', () => {
  it('renders metadata, action buttons, and escapes HTML payloads', () => {
    const entry: ArchivedOverviewEntry = {
      item_id: 'run:<img src=x onerror=alert(1)>',
      id: 'run-xss-1',
      kind: 'run',
      origin: 'antigravity',
      run_name: '<script>alert("xss")</script>',
      status: 'completed',
      workspace: '/Users/demo/<b>app</b>',
      archived_at: '2026-12-01T10:00:00Z',
      original_size_bytes: 10240,
      archive_size_bytes: 2048,
      pinned: false,
      task_count: 3,
      task_status_counts: {completed: 2, failed: 1},
      related_plan_paths: ['plans/<bad>/plan.json'],
      days_until_purgeable: 15,
    };

    const html = renderArchivedOverviewCard(entry);
    assert.equal(html.includes('<script>'), false);
    assert.equal(html.includes('<img src=x'), false);
    assert.equal(html.includes('<b>app</b>'), false);
    assert.ok(html.includes('&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;'));
    assert.ok(html.includes('10 KB -&gt; 2 KB (-80%)'));
    assert.ok(html.includes('data-archive-action="preview"'));
    assert.ok(html.includes('data-archive-action="restore"'));
    assert.ok(html.includes('data-archive-action="toggle-pin"'));
    assert.ok(html.includes('data-archive-action="purge"'));
    assert.ok(html.includes('data-days-until-purgeable="15"'));
    assert.ok(html.includes('plans/&lt;bad&gt;/plan.json'));

    // When pinned, purge button is disabled and pinned badge is rendered
    const pinnedHtml = renderArchivedOverviewCard({...entry, pinned: true});
    assert.ok(pinnedHtml.includes('archive-pinned-badge'));
    const {document: doc} = createDom();
    doc.body.innerHTML = pinnedHtml;
    const purgeBtn = doc.querySelector('[data-archive-action="purge"]') as HTMLButtonElement;
    assert.equal(purgeBtn.hasAttribute('disabled'), true);
  });
});

describe('openPurgeConfirmModal (linkedom)', () => {
  it('keeps confirm disabled until checkbox is checked and resolves true on confirm', async () => {
    const {document: doc} = createDom();
    const promise = openPurgeConfirmModal({
      count: 2,
      totalBytes: 6144,
      labels: ['run-1', '<script>x</script>'],
      doc,
    });

    const dialog = doc.querySelector('[role="dialog"]') as HTMLElement;
    assert.ok(dialog);
    assert.equal(dialog.getAttribute('aria-modal'), 'true');
    assert.equal(dialog.innerHTML.includes('<script>'), false);

    const checkbox = dialog.querySelector('[data-purge-confirm-checkbox]') as HTMLInputElement;
    const confirmBtn = dialog.querySelector('[data-purge-action="confirm"]') as HTMLButtonElement;
    assert.equal(confirmBtn.disabled, true);

    // Clicking disabled confirm does not resolve
    confirmBtn.click();
    assert.ok(doc.querySelector('[role="dialog"]'));

    // Check checkbox -> confirm becomes enabled
    checkbox.checked = true;
    checkbox.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));
    assert.equal(confirmBtn.disabled, false);

    confirmBtn.click();
    const result = await promise;
    assert.equal(result, true);
    assert.equal(doc.querySelector('[role="dialog"]'), null);
  });

  it('resolves false on cancel button, backdrop click, or Escape key', async () => {
    const {document: doc} = createDom();

    // Cancel button
    const p1 = openPurgeConfirmModal({count: 1, totalBytes: 1024, doc});
    (doc.querySelector('[data-purge-action="cancel"]') as HTMLButtonElement).click();
    assert.equal(await p1, false);
    assert.equal(doc.querySelector('[role="dialog"]'), null);

    // Backdrop click
    const p2 = openPurgeConfirmModal({count: 1, totalBytes: 1024, doc});
    const backdrop = doc.querySelector('.archive-purge-modal-backdrop') as HTMLElement;
    backdrop.click();
    assert.equal(await p2, false);

    // Escape key
    const p3 = openPurgeConfirmModal({count: 1, totalBytes: 1024, doc});
    const escEv = new doc.defaultView!.Event('keydown', {bubbles: true});
    Object.defineProperty(escEv, 'key', {value: 'Escape'});
    doc.dispatchEvent(escEv);
    assert.equal(await p3, false);
  });
});

describe('createArchiveDrawer (linkedom)', () => {
  it('defaults to selecting all candidates, updates live byte sum on uncheck, renders blocked items, and pins exempt', async () => {
    const {document: doc} = createDom();
    const archivedCalls: string[][] = [];
    const pinCalls: Array<{id: string; pinned: boolean}> = [];

    const drawer = createArchiveDrawer({
      doc,
      initialScan: makeSampleScan(),
      initialArchivedList: makeAllArchivedEntries(),
      onRefreshScan: async () => makeSampleScan(),
      onArchiveSelected: async (ids) => {
        archivedCalls.push(ids);
        return {dry_run: false, archived: []};
      },
      onPurgeSelected: async () => ({purged: []}),
      onTogglePin: async (id, pinned) => {
        pinCalls.push({id, pinned});
      },
    });
    doc.body.appendChild(drawer.element);
    drawer.open('candidates');

    assert.equal(drawer.isOpen(), true);
    assert.equal(drawer.getActiveTab(), 'candidates');

    // Both candidates checked by default -> 2048 + 1024 = 3072 bytes (3 KB)
    const statsBefore = drawer.element.querySelector('.archive-drawer-selection-stats') as HTMLElement;
    assert.equal(statsBefore.getAttribute('data-selected-count'), '2');
    assert.equal(statsBefore.getAttribute('data-selected-bytes'), '3072');
    assert.match(statsBefore.textContent || '', /3 KB/);

    // Blocked collapsible section renders with guardrail reason labels
    const blockedSection = drawer.element.querySelector('details[data-blocked-section]') as HTMLElement;
    assert.ok(blockedSection);
    const reasonBadges = Array.from(
      blockedSection.querySelectorAll('.archive-block-reason-badge'),
    ).map((el) => el.getAttribute('data-block-reason'));
    assert.deepEqual(reasonBadges, [
      'active_status',
      'uncleaned_worktree',
      'referenced_by_active_run',
      'within_recent_quota',
    ]);

    // Uncheck plan:plan-1 -> count becomes 1, bytes becomes 2048 (2 KB)
    const planCheck = drawer.element.querySelector(
      '[data-archive-candidate-check="plan:plan-1"]',
    ) as HTMLInputElement;
    planCheck.checked = false;
    planCheck.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));

    const statsAfter = drawer.element.querySelector('.archive-drawer-selection-stats') as HTMLElement;
    assert.equal(statsAfter.getAttribute('data-selected-count'), '1');
    assert.equal(statsAfter.getAttribute('data-selected-bytes'), '2048');
    assert.match(statsAfter.textContent || '', /2 KB/);

    // Click Archive Selected -> invokes callback with ['run:run-1']
    (
      drawer.element.querySelector('[data-archive-drawer-action="archive-selected"]') as HTMLButtonElement
    ).click();
    await sleep(20);
    assert.deepEqual(archivedCalls, [['run:run-1']]);

    // Click Pin exempt on run:run-1 -> invokes onTogglePin('run:run-1', true)
    (
      drawer.element.querySelector(
        '[data-archive-drawer-action="pin-exempt"][data-item-id="run:run-1"]',
      ) as HTMLButtonElement
    ).click();
    await sleep(20);
    assert.deepEqual(pinCalls, [{id: 'run:run-1', pinned: true}]);

    drawer.destroy();
  });

  it('gates Tab 2 purge behind confirm modal and toggles show-all non-pinned archives', async () => {
    const {document: doc} = createDom();
    const purgeCalls: string[][] = [];

    const drawer = createArchiveDrawer({
      doc,
      initialScan: makeSampleScan(),
      initialArchivedList: makeAllArchivedEntries(),
      onRefreshScan: async () => makeSampleScan(),
      onArchiveSelected: async () => ({dry_run: false}),
      onPurgeSelected: async (ids) => {
        purgeCalls.push(ids);
        return {purged: ids.map((id) => ({item_id: id}))};
      },
      onTogglePin: async () => {},
    });
    doc.body.appendChild(drawer.element);
    drawer.open('purge');

    assert.equal(drawer.getActiveTab(), 'purge');
    // Initially only purge_candidates (1 item)
    assert.equal(drawer.element.querySelectorAll('[data-purge-id]').length, 1);

    // Toggle "show all archived" -> shows 2 non-pinned items (excludes run:pinned-1)
    const showAll = drawer.element.querySelector('[data-archive-purge-show-all]') as HTMLInputElement;
    showAll.checked = true;
    showAll.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));
    const shownIds = Array.from(drawer.element.querySelectorAll('[data-purge-id]')).map((el) =>
      el.getAttribute('data-purge-id'),
    );
    assert.deepEqual(shownIds, ['run:old-1', 'run:recent-1']);

    // Select run:old-1
    const oldCheck = drawer.element.querySelector(
      '[data-archive-purge-check="run:old-1"]',
    ) as HTMLInputElement;
    oldCheck.checked = true;
    oldCheck.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));

    // Click Purge Selected -> opens modal; cancel does NOT call onPurgeSelected
    (
      drawer.element.querySelector('[data-archive-drawer-action="purge-selected"]') as HTMLButtonElement
    ).click();
    await sleep(10);
    const cancelBtn = doc.querySelector('.archive-purge-modal-backdrop [data-purge-action="cancel"]') as HTMLButtonElement;
    assert.ok(cancelBtn);
    cancelBtn.click();
    await sleep(20);
    assert.deepEqual(purgeCalls, []);

    // Click Purge Selected again -> check confirmation checkbox -> confirm calls onPurgeSelected
    (
      drawer.element.querySelector('[data-archive-drawer-action="purge-selected"]') as HTMLButtonElement
    ).click();
    await sleep(10);
    const modalCheckbox = doc.querySelector(
      '.archive-purge-modal-backdrop [data-purge-confirm-checkbox]',
    ) as HTMLInputElement;
    const modalConfirmBtn = doc.querySelector(
      '.archive-purge-modal-backdrop [data-purge-action="confirm"]',
    ) as HTMLButtonElement;
    assert.equal(modalConfirmBtn.disabled, true);

    modalCheckbox.checked = true;
    modalCheckbox.dispatchEvent(new doc.defaultView!.Event('change', {bubbles: true}));
    assert.equal(modalConfirmBtn.disabled, false);
    modalConfirmBtn.click();
    await sleep(20);
    assert.deepEqual(purgeCalls, [['run:old-1']]);

    drawer.destroy();
  });

  it('renders Tab 3 repo hygiene read-only notice and triggers copy/open callbacks', async () => {
    const {document: doc} = createDom();
    const copiedPaths: string[] = [];
    const openedPaths: string[] = [];

    const drawer = createArchiveDrawer({
      doc,
      initialScan: makeSampleScan(),
      onRefreshScan: async () => makeSampleScan(),
      onArchiveSelected: async () => ({dry_run: false}),
      onPurgeSelected: async () => ({purged: []}),
      onTogglePin: async () => {},
      onCopyPath: (p) => {
        copiedPaths.push(p);
      },
      onOpenFile: (p) => {
        openedPaths.push(p);
      },
    });
    doc.body.appendChild(drawer.element);
    drawer.open('repo');

    assert.equal(drawer.getActiveTab(), 'repo');
    const banner = drawer.element.querySelector('.archive-repo-readonly-banner') as HTMLElement;
    assert.ok(banner);
    assert.match(banner.textContent || '', /Git-tracked/i);

    (
      drawer.element.querySelector('[data-archive-drawer-action="copy-path"]') as HTMLButtonElement
    ).click();
    (
      drawer.element.querySelector('[data-archive-drawer-action="open-file"]') as HTMLButtonElement
    ).click();
    await sleep(10);

    assert.deepEqual(copiedPaths, ['/Users/demo/sample-app/docs/old-plan.md']);
    assert.deepEqual(openedPaths, ['/Users/demo/sample-app/docs/old-plan.md']);

    drawer.destroy();
  });
});
