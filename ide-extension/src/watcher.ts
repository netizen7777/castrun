import fs from 'node:fs';

export interface RunsDirectoryWatcherOptions {
  runsDir: string;
  onChange: () => void;
  debounceMs?: number;
  probeMs?: number;
  activeRefreshMs?: number;
  idleRefreshMs?: number;
}

export class RunsDirectoryWatcher {
  private watcher: fs.FSWatcher | null = null;
  private probeTimer: NodeJS.Timeout | null = null;
  private debounceTimer: NodeJS.Timeout | null = null;
  private refreshTimer: NodeJS.Timeout | null = null;
  private active = false;
  private disposed = false;

  private readonly options: RunsDirectoryWatcherOptions;

  constructor(options: RunsDirectoryWatcherOptions) {
    this.options = options;
    this.armWatch();
    this.armRefresh();
  }

  setActive(active: boolean): void {
    if (this.disposed || this.active === active) return;
    this.active = active;
    this.armRefresh();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.watcher?.close();
    this.watcher = null;
    if (this.probeTimer) clearInterval(this.probeTimer);
    if (this.debounceTimer) clearTimeout(this.debounceTimer);
    if (this.refreshTimer) clearInterval(this.refreshTimer);
    this.probeTimer = null;
    this.debounceTimer = null;
    this.refreshTimer = null;
  }

  private armWatch(): void {
    if (this.disposed || this.watcher) return;
    if (!fs.existsSync(this.options.runsDir)) {
      if (this.probeTimer) return;
      this.probeTimer = setInterval(() => {
        if (this.disposed || !fs.existsSync(this.options.runsDir)) return;
        if (this.probeTimer) clearInterval(this.probeTimer);
        this.probeTimer = null;
        this.attach();
      }, this.options.probeMs ?? 500);
      return;
    }
    this.attach();
  }

  private attach(): void {
    if (this.disposed || this.watcher) return;
    try {
      this.watcher = fs.watch(this.options.runsDir, {recursive: true}, () => this.schedule());
    } catch {
      try {
        this.watcher = fs.watch(this.options.runsDir, () => this.schedule());
      } catch {
        return;
      }
    }
    this.watcher.on('error', () => {
      this.watcher?.close();
      this.watcher = null;
      if (!this.disposed) this.armWatch();
    });
  }

  private schedule(): void {
    if (this.disposed) return;
    if (this.debounceTimer) clearTimeout(this.debounceTimer);
    this.debounceTimer = setTimeout(() => {
      this.debounceTimer = null;
      if (!this.disposed) this.options.onChange();
    }, this.options.debounceMs ?? 500);
  }

  private armRefresh(): void {
    if (this.refreshTimer) clearInterval(this.refreshTimer);
    this.refreshTimer = null;
    if (this.disposed) return;
    const interval = this.active
      ? (this.options.activeRefreshMs ?? 5000)
      : (this.options.idleRefreshMs ?? 15000);
    this.refreshTimer = setInterval(() => {
      if (!this.disposed) this.options.onChange();
    }, interval);
    this.refreshTimer.unref?.();
  }
}
