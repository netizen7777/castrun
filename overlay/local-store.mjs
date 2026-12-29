/**
 * Zero-dependency local disk fallback for the CastRun topbar capsule overlay daemon.
 *
 * When the loopback Admin Server (`127.0.0.1:28891`) is not running (e.g., pure
 * MCP or IDE-bridge mode without `castrun console`), this module reads run
 * manifests, live task states, pause flags, and resource locks directly from
 * `<home>` and handles local write/action fallbacks with the same schema as
 * `/api/monitor/capsule`.
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';

import { DEFAULT_CAPSULE_CONFIG } from './capsule-state.mjs';

const ORIGIN_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const SAFE_RUN_ID_RE = /^[A-Za-z0-9._-]+$/;

const ACTIVE_RUN_STATUSES = new Set(['queued', 'running', 'pending']);
const FAILED_STATUSES = new Set(['failed', 'partial', 'verify_failed']);
const TERMINAL_RUN_STATUSES = new Set([
  'completed',
  'completed_with_errors',
  'failed',
  'partial',
  'verify_failed',
]);
const BLOCKING_TASK_STATUSES = new Set(['failed', 'verify_failed', 'skipped']);

const EVENT_TAIL_BYTES = 16 * 1024;
const MAX_MANIFEST_CACHE_ENTRIES = 256;

const SECRET_PATTERNS = [
  /\b(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}/gi,
  /\b(sk-[A-Za-z0-9_-]{16,})\b/g,
  /\b(ghp_[A-Za-z0-9]{20,})\b/g,
  /\b(gho_[A-Za-z0-9]{20,})\b/g,
  /\b(github_pat_[A-Za-z0-9_]{20,})\b/g,
  /\b(AIza[0-9A-Za-z_-]{20,})\b/g,
  /\b(xox[baprs]-[A-Za-z0-9-]{10,})\b/g,
  /\b(AKIA[0-9A-Z]{16})\b/g,
  /([?&](?:api_key|apikey|token|access_token|secret|password)=)[^&\s'"]+/gi,
];

/** @type {Map<string, { mtimeMs: number, size: number, data: Record<string, any> }>} */
const manifestCache = new Map();

export function clearLocalManifestCache() {
  manifestCache.clear();
}

export function normalizeLocalOrigin(raw) {
  const cleaned = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  if (!cleaned || !ORIGIN_RE.test(cleaned)) {
    return 'unknown';
  }
  return cleaned;
}

export function isSafeRunId(runId) {
  const cleaned = typeof runId === 'string' ? runId.trim() : '';
  return Boolean(cleaned && cleaned !== '.' && cleaned !== '..' && SAFE_RUN_ID_RE.test(cleaned));
}

export function redactLocalSecrets(input) {
  if (typeof input !== 'string' || !input) {
    return '';
  }
  let out = input;
  out = out.replace(SECRET_PATTERNS[0], '$1[REDACTED]');
  out = out.replace(SECRET_PATTERNS[1], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[2], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[3], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[4], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[5], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[6], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[7], '[REDACTED]');
  out = out.replace(SECRET_PATTERNS[8], '$1[REDACTED]');
  return out;
}

function utcNowIso(nowMs = Date.now()) {
  return new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function atomicWriteJsonLocal(filePath, data) {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const base = path.basename(filePath);
  const tmpName = `.${base}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`;
  const tmpPath = path.join(dir, tmpName);
  const content = `${JSON.stringify(data, null, 2)}\n`;
  fs.writeFileSync(tmpPath, content, 'utf8');
  fs.renameSync(tmpPath, filePath);
}

function readJsonObjectOrNull(filePath) {
  try {
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
  } catch (_err) {
    return null;
  }
}

function readManifestCached(manifestPath, statObj) {
  const cached = manifestCache.get(manifestPath);
  if (
    cached &&
    cached.mtimeMs === statObj.mtimeMs &&
    cached.size === statObj.size
  ) {
    return cached.data;
  }
  const parsed = readJsonObjectOrNull(manifestPath);
  if (!parsed) {
    return null;
  }
  if (manifestCache.size >= MAX_MANIFEST_CACHE_ENTRIES) {
    const oldestKey = manifestCache.keys().next().value;
    if (oldestKey !== undefined) {
      manifestCache.delete(oldestKey);
    }
  }
  manifestCache.set(manifestPath, {
    mtimeMs: statObj.mtimeMs,
    size: statObj.size,
    data: parsed,
  });
  return parsed;
}

function defaultCheckPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === 'EPERM');
  }
}

function defaultTerminatePid(pid, platform = process.platform) {
  if (!Number.isInteger(pid) || pid <= 0) {
    return false;
  }
  if (platform === 'win32') {
    try {
      const res = spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], {
        stdio: 'ignore',
        shell: false,
      });
      if (res.status === 0) {
        return true;
      }
    } catch (_err) {
      // fall through to process.kill
    }
    try {
      process.kill(pid, 'SIGTERM');
      return true;
    } catch (_err) {
      return false;
    }
  }

  try {
    process.kill(-pid, 'SIGTERM');
    return true;
  } catch (_pgErr) {
    try {
      process.kill(pid, 'SIGTERM');
      return true;
    } catch (_err) {
      return false;
    }
  }
}

function parseIsoTimestampSeconds(raw) {
  if (typeof raw !== 'string' || !raw.trim()) {
    return null;
  }
  const ms = Date.parse(raw.trim());
  if (!Number.isFinite(ms)) {
    return null;
  }
  return ms / 1000;
}

function computeRunElapsedSeconds(run, nowSec) {
  const status = String(run.status || '');
  const createdTs = parseIsoTimestampSeconds(run.created_at);
  const updatedTs = parseIsoTimestampSeconds(run.updated_at);
  if (ACTIVE_RUN_STATUSES.has(status)) {
    if (createdTs !== null) {
      return Math.round(Math.max(0, nowSec - createdTs) * 10) / 10;
    }
    let maxTaskElapsed = 0;
    for (const t of Array.isArray(run.active_tasks) ? run.active_tasks : []) {
      if (t && typeof t === 'object' && typeof t.elapsed_seconds === 'number' && Number.isFinite(t.elapsed_seconds)) {
        if (t.elapsed_seconds > maxTaskElapsed) {
          maxTaskElapsed = t.elapsed_seconds;
        }
      }
    }
    return Math.round(Math.max(0, maxTaskElapsed) * 10) / 10;
  }
  if (createdTs !== null && updatedTs !== null) {
    return Math.round(Math.max(0, updatedTs - createdTs) * 10) / 10;
  }
  return 0;
}

function readRunnerPid(runDir) {
  const pidPath = path.join(runDir, 'runner.pid');
  try {
    const raw = fs.readFileSync(pidPath, 'utf8').trim();
    const parsed = Number.parseInt(raw, 10);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  } catch (_err) {
    return null;
  }
}

function summarizeEventLine(rawLine) {
  let obj;
  try {
    obj = JSON.parse(rawLine);
  } catch (_err) {
    return rawLine.slice(0, 100);
  }
  if (!obj || typeof obj !== 'object') {
    return null;
  }

  const ev = obj.event;
  if (ev === 'init') {
    const initObj = obj.init && typeof obj.init === 'object' ? obj.init : {};
    return `init model=${initObj.model || '-'}`;
  }
  if (ev === 'step_update') {
    const su = obj.step_update && typeof obj.step_update === 'object' ? obj.step_update : {};
    const st = String(su.step_type || '');
    const delta = typeof su.text_delta === 'string' ? su.text_delta.trim() : '';
    if (st === 'tool') {
      const toolInfo = su.tool_info && typeof su.tool_info === 'object' ? su.tool_info : null;
      const toolName = String(su.tool_name || (toolInfo && toolInfo.name) || '').trim();
      if (toolName) return `tool: ${toolName}`;
      if (delta) return `tool: ${redactLocalSecrets(delta).replace(/\s+/g, ' ').slice(0, 80)}`;
      return 'step: tool';
    }
    if (st === 'thinking') {
      return delta ? `thinking: ${delta.replace(/\s+/g, ' ').slice(0, 80)}` : 'thinking...';
    }
    if (st === 'agent_response') {
      return delta ? `reply: ${delta.replace(/\s+/g, ' ').slice(0, 80)}` : null;
    }
    if (delta) {
      return `${st}: ${delta.replace(/\s+/g, ' ').slice(0, 80)}`;
    }
    if (st) {
      return `step: ${st}`;
    }
  }
  if (ev === 'result') {
    const res = obj.result && typeof obj.result === 'object' ? obj.result : {};
    return `result: ${res.status || ''}`;
  }

  const typ = obj.type;
  if (typ === 'system') {
    const sub = String(obj.subtype || '');
    if (sub === 'init') {
      return `init model=${obj.model || '-'}`;
    }
    return sub ? `system/${sub}` : null;
  }
  if (typ === 'assistant') {
    const msg = obj.message && typeof obj.message === 'object' ? obj.message : {};
    const blocks = Array.isArray(msg.content) ? msg.content : [];
    for (const block of blocks) {
      if (!block || typeof block !== 'object') continue;
      const btype = block.type;
      if (btype === 'tool_use') {
        return `tool: ${block.name || '?'}`;
      }
      if (btype === 'text' && typeof block.text === 'string' && block.text.trim()) {
        return `reply: ${block.text.trim().replace(/\n/g, ' ').slice(0, 80)}`;
      }
      if (btype === 'thinking') {
        return 'thinking...';
      }
    }
  }
  if (typ === 'tool_call') {
    const sub = String(obj.subtype || '');
    const tc = obj.tool_call && typeof obj.tool_call === 'object' ? obj.tool_call : null;
    const name = tc ? Object.keys(tc)[0] || 'tool' : 'tool';
    return sub ? `tool(${sub}): ${name}` : `tool: ${name}`;
  }
  if (typ === 'acp_init') {
    return `init model=${obj.model || '-'}`;
  }
  if (typ === 'acp_update') {
    const upd = obj.update && typeof obj.update === 'object' ? obj.update : {};
    const utype = String(obj.update_type || upd.sessionUpdate || upd.type || '');
    let text = typeof obj.text === 'string' ? obj.text : '';
    if (!text) {
      if (upd.content && typeof upd.content === 'object' && typeof upd.content.text === 'string') {
        text = upd.content.text;
      } else if (typeof upd.content === 'string') {
        text = upd.content;
      } else if (typeof upd.text === 'string') {
        text = upd.text;
      }
    }
    if (utype === 'agent_message_chunk' && text.trim()) {
      return `reply: ${text.trim().replace(/\n/g, ' ').slice(0, 80)}`;
    }
    if (utype === 'agent_thought_chunk') {
      return 'thinking...';
    }
    if (utype === 'tool_call' || utype === 'tool_call_update') {
      const label = String(obj.title || upd.title || obj.kind || upd.kind || 'tool');
      const status = String(obj.status || upd.status || '');
      return status ? `tool(${status}): ${label}` : `tool: ${label}`;
    }
    if (utype === 'plan') {
      return 'plan updated';
    }
    return null;
  }
  if (typ === 'permission_denied') {
    const label = String(obj.title || obj.kind || 'tool');
    return `permission_denied: ${label}`;
  }
  if (typ === 'result') {
    return `result: ${obj.subtype || 'done'}`;
  }
  if (typ === 'error') {
    return `error: ${String(obj.error || obj.message || '').slice(0, 80)}`;
  }
  return null;
}

function parseStreamDeltaEvent(obj) {
  if (!obj || typeof obj !== 'object') return null;
  if (obj.event === 'step_update') {
    const su = obj.step_update && typeof obj.step_update === 'object' ? obj.step_update : null;
    if (!su) return null;
    const st = String(su.step_type || '');
    if (st === 'agent_response' || st === 'thinking') {
      const hasDelta = typeof su.text_delta === 'string';
      const isDone = String(su.state || '').toUpperCase() === 'DONE';
      if (!hasDelta && !isDone) return null;
      const stepIdx = su.step_index !== undefined && su.step_index !== null ? String(su.step_index) : '';
      const convId = typeof su.conversation_id === 'string' ? su.conversation_id : '';
      return {
        key: `step:${convId}:${stepIdx}:${st}`,
        prefix: st === 'agent_response' ? 'reply' : 'thinking',
        delta: hasDelta ? su.text_delta : '',
      };
    }
  }
  if (obj.type === 'acp_update') {
    const upd = obj.update && typeof obj.update === 'object' ? obj.update : {};
    const utype = String(obj.update_type || upd.sessionUpdate || upd.type || '');
    if (utype === 'agent_message_chunk') {
      let text = typeof obj.text === 'string' ? obj.text : '';
      if (!text) {
        if (upd.content && typeof upd.content === 'object' && typeof upd.content.text === 'string') {
          text = upd.content.text;
        } else if (typeof upd.content === 'string') {
          text = upd.content;
        } else if (typeof upd.text === 'string') {
          text = upd.text;
        }
      }
      return {
        key: 'acp:agent_message_chunk',
        prefix: 'reply',
        delta: text,
      };
    }
  }
  return null;
}

function formatMergedDeltaTitle(prefix, combinedText) {
  const normalized = String(combinedText || '').replace(/\r\n/g, '\n');
  const nonEmptyLines = normalized
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean);
  if (nonEmptyLines.length === 0) {
    return prefix === 'thinking' ? 'thinking...' : null;
  }
  let chosen = nonEmptyLines[nonEmptyLines.length - 1];
  if (chosen.length < 8 && nonEmptyLines.length > 1) {
    chosen = nonEmptyLines.slice(-3).join(' ');
  }
  chosen = redactLocalSecrets(chosen).replace(/\s+/g, ' ').trim();
  if (!chosen) {
    return prefix === 'thinking' ? 'thinking...' : null;
  }
  return `${prefix}: ${chosen.slice(0, 80)}`;
}

function readLatestEventTitle(taskDir) {
  let entries;
  try {
    entries = fs.readdirSync(taskDir);
  } catch (_err) {
    return null;
  }
  const eventFiles = [];
  for (const name of entries) {
    if (!name.startsWith('events') || !name.endsWith('.jsonl')) {
      continue;
    }
    const full = path.join(taskDir, name);
    try {
      const st = fs.statSync(full);
      if (st.isFile()) {
        eventFiles.push({ full, mtimeMs: st.mtimeMs, size: st.size });
      }
    } catch (_err) {
      // ignore disappearing file
    }
  }
  if (eventFiles.length === 0) {
    return null;
  }
  eventFiles.sort((a, b) => b.mtimeMs - a.mtimeMs);

  for (const file of eventFiles) {
    try {
      const start = Math.max(0, file.size - EVENT_TAIL_BYTES);
      const length = file.size - start;
      if (length <= 0) continue;
      const buf = Buffer.alloc(length);
      const fd = fs.openSync(file.full, 'r');
      try {
        fs.readSync(fd, buf, 0, length, start);
      } finally {
        fs.closeSync(fd);
      }
      const chunk = buf.toString('utf8');
      const lines = chunk.split(/\r?\n/);
      // If we started mid-file, drop the potentially truncated first line
      const startIndex = start > 0 ? 1 : 0;
      for (let i = lines.length - 1; i >= startIndex; i -= 1) {
        const line = lines[i].trim();
        if (!line) continue;
        let parsed = null;
        try {
          parsed = JSON.parse(line);
        } catch (_err) {
          parsed = null;
        }
        const streamInfo = parsed ? parseStreamDeltaEvent(parsed) : null;
        if (streamInfo) {
          const chunks = [streamInfo.delta];
          let j = i - 1;
          while (j >= startIndex) {
            const prevLine = lines[j].trim();
            if (!prevLine) {
              j -= 1;
              continue;
            }
            let prevObj = null;
            try {
              prevObj = JSON.parse(prevLine);
            } catch (_err) {
              break;
            }
            const prevInfo = parseStreamDeltaEvent(prevObj);
            if (!prevInfo || prevInfo.key !== streamInfo.key) {
              break;
            }
            chunks.push(prevInfo.delta);
            j -= 1;
          }
          chunks.reverse();
          const merged = formatMergedDeltaTitle(streamInfo.prefix, chunks.join(''));
          if (merged) {
            return redactLocalSecrets(merged).slice(0, 120);
          }
          i = j + 1;
          continue;
        }
        const snippet = summarizeEventLine(line);
        if (snippet) {
          return redactLocalSecrets(snippet).slice(0, 120);
        }
      }
    } catch (_err) {
      // ignore transient read error
    }
  }
  return null;
}

function liveOverridesResult(manifestStatus, res, live) {
  if (!res) {
    return true;
  }
  return (
    ACTIVE_RUN_STATUSES.has(String(manifestStatus || '')) &&
    String((live && live.status) || '') === 'running'
  );
}

function computeStaleSkippedTaskIds(manifestStatus, tasks, resultsMap, liveById) {
  if (!ACTIVE_RUN_STATUSES.has(String(manifestStatus || ''))) {
    return new Set();
  }
  const taskById = new Map();
  for (const t of tasks) {
    if (t && typeof t.id === 'string' && t.id) {
      taskById.set(t.id, t);
    }
  }
  const memo = new Map();
  const visiting = new Set();

  function effectiveStatus(tid) {
    if (memo.has(tid)) return memo.get(tid);
    const res = resultsMap[tid] || null;
    const live = liveById.get(tid) || {};
    if (liveOverridesResult(manifestStatus, res, live)) {
      const st = String(live.status || 'pending');
      memo.set(tid, st);
      return st;
    }
    const resStatus = String(res.status || 'pending');
    if (resStatus !== 'skipped') {
      memo.set(tid, resStatus);
      return resStatus;
    }
    const task = taskById.get(tid);
    const deps = task && Array.isArray(task.depends_on) ? task.depends_on : [];
    if (deps.length === 0 || visiting.has(tid)) {
      memo.set(tid, resStatus);
      return resStatus;
    }
    visiting.add(tid);
    let upstreamFailed = false;
    try {
      upstreamFailed = deps.some((dep) => BLOCKING_TASK_STATUSES.has(effectiveStatus(String(dep))));
    } finally {
      visiting.delete(tid);
    }
    const st = upstreamFailed ? 'skipped' : 'pending';
    memo.set(tid, st);
    return st;
  }

  const stale = new Set();
  for (const t of tasks) {
    if (!t || typeof t.id !== 'string' || !t.id) continue;
    const res = resultsMap[t.id];
    if (res && res.status === 'skipped' && effectiveStatus(t.id) === 'pending') {
      stale.add(t.id);
    }
  }
  return stale;
}

/**
 * Read `<home>/state/pause_writes.json`, failing closed on corruption
 * to match `castrun/security.py::get_writes_paused_state`.
 */
export function readLocalPauseWritesState(homeDir) {
  const filePath = path.join(homeDir, 'state', 'pause_writes.json');
  if (!fs.existsSync(filePath)) {
    return { paused: false, reason: '', updated_at: null };
  }
  let parsed;
  try {
    parsed = JSON.parse(fs.readFileSync(filePath, 'utf8'));
  } catch (err) {
    return {
      paused: true,
      reason: `Corrupted pause_writes.json: ${err instanceof Error ? err.message : String(err)}`,
      updated_at: null,
    };
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return {
      paused: true,
      reason: 'Invalid pause_writes.json: expected JSON object',
      updated_at: null,
    };
  }
  return {
    paused: Boolean(parsed.paused),
    reason: typeof parsed.reason === 'string' ? parsed.reason : String(parsed.reason || ''),
    updated_at: parsed.updated_at ?? null,
  };
}

/**
 * Atomically persist `<home>/state/pause_writes.json`.
 */
export function writeLocalPauseWritesState(homeDir, paused, reason = '', nowMs = Date.now()) {
  const filePath = path.join(homeDir, 'state', 'pause_writes.json');
  const payload = {
    paused: Boolean(paused),
    reason: String(reason || ''),
    updated_at: new Date(nowMs).toISOString(),
  };
  atomicWriteJsonLocal(filePath, payload);
  return payload;
}

/**
 * Read `<home>/state/capsule_ack.json` containing per-origin acknowledged failure signatures.
 *
 * @param {string} homeDir
 * @returns {Record<string, { failure_signature: string, updated_at: string | null }>}
 */
export function readLocalCapsuleAckState(homeDir) {
  if (!homeDir) return {};
  const filePath = path.join(homeDir, 'state', 'capsule_ack.json');
  let raw;
  try {
    raw = fs.readFileSync(filePath, 'utf-8');
  } catch (_err) {
    return {};
  }
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (_err) {
    return {};
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return {};
  }
  const out = {};
  for (const [rawOrigin, entry] of Object.entries(parsed)) {
    const key = normalizeLocalOrigin(rawOrigin);
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) continue;
    const sig = typeof entry.failure_signature === 'string' ? entry.failure_signature.trim() : '';
    if (!sig) continue;
    out[key] = {
      failure_signature: sig,
      updated_at: typeof entry.updated_at === 'string' ? entry.updated_at : null,
    };
  }
  return out;
}

/**
 * Atomically persist the acknowledged failure signature for a given origin under
 * `<home>/state/capsule_ack.json` so all windows/hosts sharing the same origin
 * stay synchronized across reloads and restarts.
 */
export function writeLocalCapsuleAckState(homeDir, origin, failureSignature, nowMs = Date.now()) {
  const originKey = normalizeLocalOrigin(origin);
  const sig = typeof failureSignature === 'string' ? failureSignature.trim() : '';
  const current = readLocalCapsuleAckState(homeDir);
  if (sig) {
    current[originKey] = {
      failure_signature: sig,
      updated_at: new Date(nowMs).toISOString(),
    };
  } else {
    delete current[originKey];
  }
  const filePath = path.join(homeDir, 'state', 'capsule_ack.json');
  atomicWriteJsonLocal(filePath, current);
  return current[originKey] || null;
}

function normalizeCapsuleConfigForSnapshot(cfg) {
  const cap = cfg && cfg.capsule && typeof cfg.capsule === 'object' ? cfg.capsule : {};
  const hover = cap.hover && typeof cap.hover === 'object' ? cap.hover : {};
  const recentRaw = Number(hover.recent_runs_limit);
  const recentRunsLimit = Number.isFinite(recentRaw)
    ? Math.max(1, Math.min(5, Math.trunc(recentRaw)))
    : DEFAULT_CAPSULE_CONFIG.hover.recent_runs_limit;
  return {
    ...DEFAULT_CAPSULE_CONFIG,
    ...cap,
    hover: {
      ...DEFAULT_CAPSULE_CONFIG.hover,
      ...hover,
      recent_runs_limit: recentRunsLimit,
    },
  };
}

function runSortRank(status) {
  const st = String(status || '');
  if (st === 'running') return 0;
  if (st === 'needs_input') return 1;
  if (ACTIVE_RUN_STATUSES.has(st)) return 2;
  return 3;
}

function resolveLocalProjectMetadata(manifest) {
  const routes = Array.isArray(manifest?.routes) ? manifest.routes : [];
  const tasks = Array.isArray(manifest?.plan?.tasks) ? manifest.plan.tasks : [];
  const candidates = [];
  for (const r of routes) {
    if (r && typeof r.workspace_path === 'string' && r.workspace_path.trim()) {
      candidates.push(r.workspace_path.trim());
    }
  }
  for (const r of routes) {
    if (r && typeof r.primary_repo === 'string' && r.primary_repo.trim()) {
      candidates.push(r.primary_repo.trim());
    }
  }
  for (const t of tasks) {
    if (t && typeof t.workspace === 'string' && t.workspace.trim()) {
      candidates.push(t.workspace.trim());
    }
  }
  for (const val of candidates) {
    if (val.endsWith('.code-workspace')) {
      const norm = val.replace(/\\/g, '/').replace(/\/+$/, '') || val;
      const base = path.posix.basename(norm, '.code-workspace') || norm;
      return {
        project_key: norm,
        project_label: base,
        project_path: norm,
      };
    }
    if (val.includes('/') || val.includes('\\') || val.startsWith('~')) {
      const norm = val.replace(/\\/g, '/').replace(/\/+$/, '') || val;
      const base = path.posix.basename(norm) || norm;
      return {
        project_key: norm,
        project_label: base,
        project_path: norm,
      };
    }
    return {
      project_key: `ws:${val}`,
      project_label: val,
      project_path: '',
    };
  }
  return {
    project_key: 'unknown',
    project_label: '',
    project_path: '',
  };
}

function collectRunNeedsInputTasks({ manifest, runDir, tasks, resultsMap, activeTasks, liveById }) {
  const orderedIds = [];
  const seenIds = new Set();
  const taskMap = new Map();
  for (const task of tasks) {
    if (task && typeof task.id === 'string' && task.id && !seenIds.has(task.id)) {
      seenIds.add(task.id);
      orderedIds.push(task.id);
      taskMap.set(task.id, task);
    }
  }
  for (const tid of Object.keys(resultsMap)) {
    if (tid && !seenIds.has(tid)) {
      seenIds.add(tid);
      orderedIds.push(tid);
    }
  }

  const routes = Array.isArray(manifest.routes) ? manifest.routes : [];
  const routeMap = new Map();
  for (const rt of routes) {
    if (rt && typeof rt.task_id === 'string') {
      routeMap.set(rt.task_id, rt);
    }
  }

  const activeById = new Map();
  for (const t of activeTasks) {
    if (t && typeof t.task_id === 'string' && t.task_id) {
      activeById.set(t.task_id, t);
    }
  }

  const manifestStatus = String(manifest.status || '');
  const items = [];

  for (const tid of orderedIds) {
    const res = resultsMap[tid] && typeof resultsMap[tid] === 'object' ? resultsMap[tid] : null;
    let live = liveById && liveById.has(tid) ? liveById.get(tid) : null;
    const loadLive = () => {
      if (live === null) {
        const statusPath = path.join(runDir, 'tasks', tid, 'status.json');
        live = readJsonObjectOrNull(statusPath) || {};
      }
      return live;
    };

    let effStatus = '';
    if (activeById.has(tid)) {
      effStatus = String(activeById.get(tid).status || '');
    } else if (res) {
      effStatus = String(res.status || '');
    } else if (manifestStatus === 'needs_input') {
      effStatus = String(loadLive().status || '');
    }

    if (effStatus !== 'needs_input') {
      continue;
    }

    let pqObj = null;
    if (res && res.pending_question && typeof res.pending_question === 'object') {
      pqObj = res.pending_question;
    } else {
      const liveData = loadLive();
      if (liveData && liveData.pending_question && typeof liveData.pending_question === 'object') {
        pqObj = liveData.pending_question;
      }
    }

    const rawQuestion = pqObj && typeof pqObj.question === 'string'
      ? pqObj.question
      : String((pqObj && pqObj.question) || '');
    const rawAskedAt = pqObj && typeof pqObj.asked_at === 'string'
      ? pqObj.asked_at
      : String((pqObj && pqObj.asked_at) || '');
    const rawContext = pqObj && typeof pqObj.context === 'string'
      ? pqObj.context
      : String((pqObj && pqObj.context) || '');
    const rawOptions = pqObj && Array.isArray(pqObj.options) ? pqObj.options : [];
    const options = [];
    for (const opt of rawOptions) {
      if (!opt || typeof opt !== 'object') continue;
      options.push({
        id: String(opt.id || ''),
        label: redactLocalSecrets(String(opt.label || '')),
        recommended: Boolean(opt.recommended),
      });
    }
    const allowFreeText =
      pqObj && typeof pqObj === 'object' && pqObj.allow_free_text !== undefined && pqObj.allow_free_text !== null
        ? Boolean(pqObj.allow_free_text)
        : true;

    const activeItem = activeById.get(tid) || null;
    const route = routeMap.get(tid) || null;
    const task = taskMap.get(tid) || null;
    const role = (activeItem && activeItem.role) || (route && route.role) || (task && task.role) || null;
    const roleLabel = (activeItem && activeItem.role_label) || (route && route.role_label) || null;
    const worker = String(
      (activeItem && activeItem.worker) ||
      (res && res.worker) ||
      (route && route.worker) ||
      '-',
    );

    items.push({
      task_id: tid,
      question: redactLocalSecrets(rawQuestion),
      asked_at: redactLocalSecrets(rawAskedAt),
      context: redactLocalSecrets(rawContext),
      options,
      allow_free_text: allowFreeText,
      role,
      role_label: roleLabel,
      worker,
    });
  }

  return items;
}

/**
 * Collect a `/api/monitor/capsule`-compatible snapshot directly from `<home>`.
 *
 * @param {{
 *   homeDir: string,
 *   origin?: string,
 *   config?: Record<string, any> | null,
 *   limit?: number | null,
 *   nowMs?: number,
 *   isPidAlive?: (pid: number) => boolean,
 * }} options
 */
export function collectLocalCapsuleSnapshot(options = {}) {
  const homeDir = path.resolve(String(options.homeDir || ''));
  const origin = normalizeLocalOrigin(options.origin);
  const cfg = options.config && typeof options.config === 'object' ? options.config : {};
  const capsuleConfig = normalizeCapsuleConfigForSnapshot(cfg);
  const defaultLimit = capsuleConfig.hover.recent_runs_limit;
  const limitRaw = options.limit !== undefined && options.limit !== null ? Number(options.limit) : defaultLimit;
  const limit = Number.isFinite(limitRaw) ? Math.max(1, Math.min(5, Math.trunc(limitRaw))) : defaultLimit;

  const historyLimitRaw = Number(cfg?.view?.history_limit);
  const historyLimit = Number.isFinite(historyLimitRaw) && historyLimitRaw > 0 ? Math.trunc(historyLimitRaw) : 30;
  const scanLimit = Math.max(50, historyLimit, limit);

  const nowMs = Number.isFinite(Number(options.nowMs)) ? Number(options.nowMs) : Date.now();
  const nowSec = nowMs / 1000;
  const checkPidAlive = typeof options.isPidAlive === 'function' ? options.isPidAlive : defaultCheckPidAlive;

  const pauseState = readLocalPauseWritesState(homeDir);
  const runsRoot = path.join(homeDir, 'runs', origin);

  /** @type {Array<{ runDir: string, manifestPath: string, mtimeMs: number, size: number }>} */
  const dirCandidates = [];
  try {
    const names = fs.readdirSync(runsRoot);
    for (const name of names) {
      const runDir = path.join(runsRoot, name);
      const manifestPath = path.join(runDir, 'manifest.json');
      try {
        const st = fs.statSync(manifestPath);
        if (st.isFile()) {
          dirCandidates.push({
            runDir,
            manifestPath,
            mtimeMs: st.mtimeMs,
            size: st.size,
          });
        }
      } catch (_err) {
        // not a run directory with manifest.json
      }
    }
  } catch (_err) {
    // runsRoot does not exist yet
  }

  // Sort candidates by manifest mtime descending so large histories only parse recent runs.
  dirCandidates.sort((a, b) => b.mtimeMs - a.mtimeMs);
  const scannedCandidates = dirCandidates.slice(0, scanLimit);

  /** @type {Array<{ mtimeMs: number, updatedAt: string, run: Record<string, any>, manifest: Record<string, any>, runDir: string }>} */
  const parsedEntries = [];
  const activeLocks = [];

  for (const cand of scannedCandidates) {
    const manifest = readManifestCached(cand.manifestPath, cand);
    if (!manifest) continue;

    const runId = typeof manifest.run_id === 'string' && manifest.run_id.trim()
      ? manifest.run_id.trim()
      : path.basename(cand.runDir);
    const runName = typeof manifest.run_name === 'string' && manifest.run_name.trim()
      ? manifest.run_name.trim()
      : (manifest.plan && typeof manifest.plan.run_name === 'string' && manifest.plan.run_name.trim())
        ? manifest.plan.run_name.trim()
        : runId;
    const status = String(manifest.status || 'unknown');
    const tasks = Array.isArray(manifest?.plan?.tasks) ? manifest.plan.tasks : [];
    const routes = Array.isArray(manifest.routes) ? manifest.routes : [];
    const resultsMap = manifest.results && typeof manifest.results === 'object' ? manifest.results : {};
    const routeMap = new Map();
    for (const rt of routes) {
      if (rt && typeof rt.task_id === 'string') {
        routeMap.set(rt.task_id, rt);
      }
    }

    const isActiveRun = ACTIVE_RUN_STATUSES.has(status);
    const activeTasks = [];
    let liveById = null;
    let completedCount = 0;
    let failedCount = 0;

    if (isActiveRun) {
      liveById = new Map();
      for (const task of tasks) {
        if (!task || typeof task.id !== 'string' || !task.id) continue;
        const statusPath = path.join(cand.runDir, 'tasks', task.id, 'status.json');
        liveById.set(task.id, readJsonObjectOrNull(statusPath) || {});
      }
      const staleSkipped = computeStaleSkippedTaskIds(status, tasks, resultsMap, liveById);

      const runnerPid = readRunnerPid(cand.runDir);
      const runnerAliveOrUnknown = runnerPid === null ? true : Boolean(checkPidAlive(runnerPid));

      for (const task of tasks) {
        if (!task || typeof task.id !== 'string' || !task.id) continue;
        const route = routeMap.get(task.id) || null;
        const res = resultsMap[task.id] || null;
        const live = liveById.get(task.id) || {};
        const isStaleSkipped = staleSkipped.has(task.id);
        const useLive = liveOverridesResult(status, res, live) || isStaleSkipped;

        let tStatus;
        let worker;
        let model;
        let elapsedSeconds = null;

        if (!useLive && res) {
          tStatus = String(res.status || 'pending');
          worker = String(res.worker || (route && route.worker) || '-');
          model = String(res.model || (route && route.model) || '-');
          elapsedSeconds = typeof res.duration_seconds === 'number' ? res.duration_seconds : null;
        } else {
          tStatus = isStaleSkipped ? 'pending' : String(live.status || 'pending');
          worker = String(live.worker || (route && route.worker) || '-');
          model = String(live.model || (route && route.model) || '-');
          const startedAt = isStaleSkipped ? null : Number(live.started_at);
          if (Number.isFinite(startedAt) && startedAt > 0) {
            elapsedSeconds = Math.round(Math.max(0, nowSec - startedAt) * 10) / 10;
          }
        }

        const role = (route && route.role) || task.role || null;
        const roleLabel = (route && route.role_label) || null;
        const resourceLocks = Array.isArray(task.resource_locks)
          ? task.resource_locks.map((lk) => String(lk || '').trim()).filter(Boolean)
          : [];

        let latestTitle = null;
        if (useLive && !isStaleSkipped && ACTIVE_RUN_STATUSES.has(tStatus)) {
          latestTitle = readLatestEventTitle(path.join(cand.runDir, 'tasks', task.id));
        }

        activeTasks.push({
          task_id: task.id,
          status: tStatus,
          worker,
          model,
          role,
          role_label: roleLabel,
          resource_locks: resourceLocks,
          elapsed_seconds: elapsedSeconds,
          latest_title: latestTitle,
        });

        if (tStatus === 'completed') {
          completedCount += 1;
        } else if (tStatus === 'failed' || tStatus === 'verify_failed' || tStatus === 'skipped') {
          failedCount += 1;
        }

        if (runnerAliveOrUnknown && tStatus === 'running' && resourceLocks.length > 0) {
          const seenTaskLocks = new Set();
          for (const lockName of resourceLocks) {
            if (seenTaskLocks.has(lockName)) continue;
            seenTaskLocks.add(lockName);
            activeLocks.push({
              lock: lockName,
              run_id: runId,
              run_name: runName,
              task_id: task.id,
              worker,
              model,
              started_at: live.started_at ?? null,
            });
          }
        }
      }
    } else {
      for (const res of Object.values(resultsMap)) {
        if (!res || typeof res !== 'object') continue;
        const st = String(res.status || '');
        if (st === 'completed') {
          completedCount += 1;
        } else if (st === 'failed' || st === 'verify_failed' || st === 'skipped') {
          failedCount += 1;
        }
      }
    }

    const runNeedsInputTasks = collectRunNeedsInputTasks({
      manifest,
      runDir: cand.runDir,
      tasks,
      resultsMap,
      activeTasks,
      liveById,
    });

    const projectMeta = resolveLocalProjectMetadata(manifest);

    parsedEntries.push({
      mtimeMs: cand.mtimeMs,
      updatedAt: typeof manifest.updated_at === 'string' ? manifest.updated_at : '',
      manifest,
      runDir: cand.runDir,
      run: {
        run_id: runId,
        run_name: redactLocalSecrets(runName),
        status,
        created_at: manifest.created_at ?? null,
        updated_at: manifest.updated_at ?? null,
        project_key: projectMeta.project_key,
        project_label: projectMeta.project_label,
        project_path: projectMeta.project_path,
        completed_count: completedCount,
        task_count: tasks.length,
        failed_count: failedCount,
        needs_input_count: runNeedsInputTasks.length,
        needs_input_tasks: runNeedsInputTasks,
        active_tasks: activeTasks,
      },
    });
  }

  // Primary sort matches `timeline.py::list_runs`: updated_at desc, mtime desc.
  parsedEntries.sort((a, b) => {
    if (a.updatedAt !== b.updatedAt) {
      return a.updatedAt < b.updatedAt ? 1 : -1;
    }
    return b.mtimeMs - a.mtimeMs;
  });

  // Secondary stable sort matches `admin_server.py::_collect_capsule_snapshot`.
  const orderedEntries = [...parsedEntries].sort(
    (a, b) => runSortRank(a.run.status) - runSortRank(b.run.status),
  );

  const activeEntries = orderedEntries.filter((e) => ACTIVE_RUN_STATUSES.has(e.run.status));
  const activeCount = activeEntries.length;

  const needsInputTasks = [];
  for (const entry of orderedEntries) {
    const r = entry.run;
    for (const item of Array.isArray(r.needs_input_tasks) ? r.needs_input_tasks : []) {
      needsInputTasks.push({
        run_id: r.run_id,
        run_name: r.run_name,
        task_id: String(item.task_id || ''),
        question: String(item.question || ''),
        asked_at: String(item.asked_at || ''),
        context: String(item.context || ''),
        options: Array.isArray(item.options) ? item.options : [],
        allow_free_text:
          item.allow_free_text !== undefined && item.allow_free_text !== null
            ? Boolean(item.allow_free_text)
            : true,
        role: item.role ?? null,
        role_label: item.role_label ?? null,
        worker: String(item.worker || '-'),
      });
    }
  }
  const needsInputCount = needsInputTasks.length;

  let runningTasks = 0;
  let queuedTasks = 0;
  let completedTasks = 0;
  let failedTasks = 0;
  let totalTasks = 0;
  let maxActiveElapsed = 0;

  for (const entry of activeEntries) {
    const r = entry.run;
    for (const t of r.active_tasks) {
      if (t.status === 'running') {
        runningTasks += 1;
      } else if (t.status === 'pending' || t.status === 'queued') {
        queuedTasks += 1;
      }
    }
    completedTasks += r.completed_count;
    failedTasks += r.failed_count;
    totalTasks += r.task_count;
    const elapsed = computeRunElapsedSeconds(r, nowSec);
    if (elapsed > maxActiveElapsed) {
      maxActiveElapsed = elapsed;
    }
  }

  const elapsedSeconds = Math.round(maxActiveElapsed * 10) / 10;
  const selectedEntries = orderedEntries.slice(0, limit);

  const capsuleRuns = selectedEntries.map((entry) => {
    const r = entry.run;
    return {
      run_id: r.run_id,
      run_name: r.run_name,
      status: r.status,
      completed_count: r.completed_count,
      task_count: r.task_count,
      failed_count: r.failed_count,
      elapsed_seconds: computeRunElapsedSeconds(r, nowSec),
      active_tasks: r.active_tasks,
      project_key: r.project_key,
      project_label: r.project_label,
      project_path: r.project_path,
      created_at: r.created_at,
      updated_at: r.updated_at,
    };
  });

  const hasUnreadFailure =
    failedTasks > 0 ||
    selectedEntries.some(
      (entry) => FAILED_STATUSES.has(entry.run.status) || entry.run.failed_count > 0,
    );

  const niQuestions = new Map();
  for (const item of needsInputTasks) {
    if (item.run_id && item.task_id) {
      niQuestions.set(`${item.run_id}:${item.task_id}`, item.question);
    }
  }

  /** @type {Array<{ prio: number, agent: Record<string, any> }>} */
  const agentCandidates = [];
  const seenAgentKeys = new Set();

  for (const entry of activeEntries) {
    const rid = entry.run.run_id;
    for (const t of entry.run.active_tasks) {
      let prio = -1;
      if (t.status === 'needs_input') {
        prio = 0;
      } else if (t.status === 'running') {
        prio = 1;
      } else if (t.status === 'failed' || t.status === 'verify_failed') {
        prio = 2;
      } else if (t.status === 'pending' || t.status === 'queued') {
        prio = 3;
      } else if (t.status === 'completed') {
        prio = 4;
      } else {
        continue;
      }
      const tid = String(t.task_id || '');
      const key = `${rid}:${tid}`;
      if (!tid || seenAgentKeys.has(key)) continue;
      seenAgentKeys.add(key);
      let latestTitle = t.latest_title;
      if (t.status === 'needs_input' && !(typeof latestTitle === 'string' && latestTitle.trim())) {
        const qSnippet = redactLocalSecrets(String(niQuestions.get(key) || '').trim()).slice(0, 120);
        latestTitle = qSnippet || null;
      }
      agentCandidates.push({
        prio,
        agent: {
          key,
          run_id: rid,
          task_id: tid,
          role: t.role,
          role_label: t.role_label,
          worker: t.worker || '-',
          status: t.status,
          latest_title: latestTitle,
        },
      });
    }
  }

  for (const item of needsInputTasks) {
    const rid = String(item.run_id || '');
    const tid = String(item.task_id || '');
    const key = `${rid}:${tid}`;
    if (!rid || !tid || seenAgentKeys.has(key)) continue;
    seenAgentKeys.add(key);
    const qSnippet = redactLocalSecrets(String(item.question || '').trim()).slice(0, 120);
    agentCandidates.push({
      prio: 0,
      agent: {
        key,
        run_id: rid,
        task_id: tid,
        role: item.role ?? null,
        role_label: item.role_label ?? null,
        worker: String(item.worker || '-'),
        status: 'needs_input',
        latest_title: qSnippet || null,
      },
    });
  }

  if (agentCandidates.length < 12) {
    for (const entry of selectedEntries) {
      if (ACTIVE_RUN_STATUSES.has(entry.run.status)) continue;
      if (entry.run.failed_count <= 0 && !FAILED_STATUSES.has(entry.run.status)) continue;
      const rid = entry.run.run_id;
      const manifest = entry.manifest;
      const tasks = Array.isArray(manifest?.plan?.tasks) ? manifest.plan.tasks : [];
      const routes = Array.isArray(manifest.routes) ? manifest.routes : [];
      const resultsMap = manifest.results && typeof manifest.results === 'object' ? manifest.results : {};
      const routeMap = new Map();
      for (const rt of routes) {
        if (rt && typeof rt.task_id === 'string') {
          routeMap.set(rt.task_id, rt);
        }
      }
      for (const task of tasks) {
        if (!task || typeof task.id !== 'string' || !task.id) continue;
        const res = resultsMap[task.id];
        if (!res || (res.status !== 'failed' && res.status !== 'verify_failed')) continue;
        const key = `${rid}:${task.id}`;
        if (seenAgentKeys.has(key)) continue;
        seenAgentKeys.add(key);
        const rt = routeMap.get(task.id) || null;
        const role = (rt && rt.role) || task.role || null;
        const roleLabel = (rt && rt.role_label) || null;
        const rawTitle = String(res.error || res.response_summary || '').trim();
        const latestTitle = rawTitle ? redactLocalSecrets(rawTitle).slice(0, 120) : null;
        agentCandidates.push({
          prio: 2,
          agent: {
            key,
            run_id: rid,
            task_id: task.id,
            role,
            role_label: roleLabel,
            worker: String(res.worker || (rt && rt.worker) || '-'),
            status: String(res.status),
            latest_title: latestTitle,
          },
        });
        if (agentCandidates.length >= 12) break;
      }
      if (agentCandidates.length >= 12) break;
    }
  }

  agentCandidates.sort((a, b) => a.prio - b.prio);
  const miniOfficeAgents = agentCandidates.slice(0, 12).map((item) => item.agent);

  activeLocks.sort((a, b) => {
    if (a.lock !== b.lock) return a.lock < b.lock ? -1 : 1;
    if (a.run_id !== b.run_id) return a.run_id < b.run_id ? -1 : 1;
    return a.task_id < b.task_id ? -1 : a.task_id > b.task_id ? 1 : 0;
  });

  const officeFpsMode =
    cfg?.office?.fps_mode === 'eco' || cfg?.office?.fps_mode === 'static'
      ? cfg.office.fps_mode
      : 'normal';
  const reducedMotion =
    cfg?.appearance?.reduced_motion === 'always' || cfg?.appearance?.reduced_motion === 'never'
      ? cfg.appearance.reduced_motion
      : 'system';
  const language =
    typeof cfg?.appearance?.language === 'string' && cfg.appearance.language.trim()
      ? cfg.appearance.language.trim()
      : 'auto';

  return {
    origin,
    active_count: activeCount,
    running_tasks: runningTasks,
    queued_tasks: queuedTasks,
    completed_tasks: completedTasks,
    failed_tasks: failedTasks,
    total_tasks: totalTasks,
    needs_input_count: needsInputCount,
    needs_input_tasks: needsInputTasks,
    elapsed_seconds: elapsedSeconds,
    has_unread_failure: hasUnreadFailure,
    pause_writes: pauseState,
    active_locks: activeLocks,
    runs: capsuleRuns,
    mini_office_agents: miniOfficeAgents,
    capsule_config: capsuleConfig,
    office_fps_mode: officeFpsMode,
    reduced_motion: reducedMotion,
    language,
  };
}

/**
 * Build a handoff prompt directly from `<home>/runs/<origin>/<runId>/manifest.json`.
 */
export function buildLocalHandoff({ homeDir, origin, runId } = {}) {
  if (!isSafeRunId(runId)) {
    throw new Error(`Invalid run_id: ${String(runId || '')}`);
  }
  const cleanOrigin = normalizeLocalOrigin(origin);
  const manifestPath = path.join(path.resolve(String(homeDir || '')), 'runs', cleanOrigin, runId.trim(), 'manifest.json');
  const manifest = readJsonObjectOrNull(manifestPath);
  if (!manifest) {
    throw new Error(`Run '${runId}' not found`);
  }

  const rid = String(manifest.run_id || runId.trim());
  const runName = redactLocalSecrets(String(manifest.run_name || rid));
  const status = String(manifest.status || 'unknown');
  const effectiveOrigin = normalizeLocalOrigin(manifest.origin || cleanOrigin);
  const originSuffix = effectiveOrigin && effectiveOrigin !== 'unknown' ? ` --origin ${effectiveOrigin}` : '';

  const tasks = Array.isArray(manifest?.plan?.tasks) ? manifest.plan.tasks : [];
  const resultsMap = manifest.results && typeof manifest.results === 'object' ? manifest.results : {};
  const ctxFiles = [];
  for (const task of tasks) {
    if (!task || !Array.isArray(task.context_files)) continue;
    for (const f of task.context_files) {
      if (typeof f === 'string' && f && !ctxFiles.includes(f)) {
        ctxFiles.push(f);
      }
    }
  }

  const lines = [`Run ${rid} (${runName}) | status=${status}`];
  if (TERMINAL_RUN_STATUSES.has(status)) {
    for (const [tid, res] of Object.entries(resultsMap)) {
      if (!res || typeof res !== 'object') continue;
      let changedCount = 0;
      if (res.changed_files && typeof res.changed_files === 'object') {
        for (const arr of Object.values(res.changed_files)) {
          if (Array.isArray(arr)) changedCount += arr.length;
        }
      }
      const duration = typeof res.duration_seconds === 'number' ? res.duration_seconds : 0;
      lines.push(
        `- ${tid}: status=${res.status || 'unknown'}, worker=${res.worker || '-'}, model=${res.model || '-'}, changed=${changedCount}, verify_exit=${res.verify_exit_code ?? 'null'}, duration=${duration}s`,
      );
    }
    lines.push(`1. Inspect details: castrun inspect ${rid}${originSuffix}`);
    lines.push('2. Review changed files, verify outputs, and any failed/skipped tasks.');
    if (ctxFiles.length > 0) {
      lines.push(`3. Context files: ${ctxFiles.map((f) => `\`${f}\``).join(', ')}`);
    }
  } else {
    lines.push(`1. Wait for completion: castrun status ${rid} --wait${originSuffix}`);
    lines.push(`2. Inspect results: castrun inspect ${rid}${originSuffix}`);
    lines.push('3. Review changed files, verify outputs, and any failed/skipped tasks.');
    if (ctxFiles.length > 0) {
      lines.push(`4. Context files: ${ctxFiles.map((f) => `\`${f}\``).join(', ')}`);
    }
  }
  lines.push(`Rework command: castrun rework ${rid}${originSuffix}`);

  return {
    run_id: rid,
    handoff_prompt: lines.join('\n'),
  };
}

function markUnfinishedTasksFailed(manifest, errorMsg) {
  const tasks = Array.isArray(manifest?.plan?.tasks) ? manifest.plan.tasks : [];
  const routes = Array.isArray(manifest.routes) ? manifest.routes : [];
  const routeMap = new Map();
  for (const rt of routes) {
    if (rt && typeof rt.task_id === 'string') {
      routeMap.set(rt.task_id, rt);
    }
  }
  if (!manifest.results || typeof manifest.results !== 'object') {
    manifest.results = {};
  }
  for (const task of tasks) {
    if (!task || typeof task.id !== 'string' || !task.id) continue;
    const existing = manifest.results[task.id];
    if (!existing || ACTIVE_RUN_STATUSES.has(String(existing.status || ''))) {
      const rt = routeMap.get(task.id) || null;
      manifest.results[task.id] = {
        task_id: task.id,
        status: 'failed',
        worker: (rt && rt.worker) || '-',
        model: (rt && rt.model) || '-',
        error: errorMsg,
      };
    }
  }
}

/**
 * Local fallback for `killRun` matching `castrun/timeline.py::kill_run_process`.
 */
export function killLocalRun({
  homeDir,
  origin,
  runId,
  platform = process.platform,
  nowMs = Date.now(),
  isPidAlive = defaultCheckPidAlive,
  terminatePid = defaultTerminatePid,
} = {}) {
  if (!isSafeRunId(runId)) {
    return { run_id: String(runId || ''), killed: false, reason: 'invalid run_id', status: 'unknown' };
  }
  const cleanOrigin = normalizeLocalOrigin(origin);
  const runDir = path.join(path.resolve(String(homeDir || '')), 'runs', cleanOrigin, runId.trim());
  const manifestPath = path.join(runDir, 'manifest.json');
  const manifest = readJsonObjectOrNull(manifestPath);
  if (!manifest) {
    return { run_id: runId.trim(), killed: false, reason: 'run not found', status: 'unknown' };
  }

  const pid = readRunnerPid(runDir);
  const alive = pid !== null ? Boolean(isPidAlive(pid)) : false;
  if (pid === null || !alive) {
    if (ACTIVE_RUN_STATUSES.has(String(manifest.status || ''))) {
      manifest.status = 'failed';
      manifest.updated_at = utcNowIso(nowMs);
      markUnfinishedTasksFailed(manifest, 'Stopped: runner process not running');
      atomicWriteJsonLocal(manifestPath, manifest);
      manifestCache.delete(manifestPath);
      return {
        run_id: runId.trim(),
        killed: false,
        archived: true,
        reason: 'process not running; marked failed',
        status: manifest.status,
      };
    }
    return {
      run_id: runId.trim(),
      killed: false,
      archived: false,
      reason: 'process not running',
      status: String(manifest.status || 'unknown'),
    };
  }

  let terminated = false;
  try {
    terminated = Boolean(terminatePid(pid, platform));
  } catch (err) {
    return {
      run_id: runId.trim(),
      killed: false,
      reason: err instanceof Error ? err.message : String(err),
      status: String(manifest.status || 'unknown'),
    };
  }

  if (!terminated) {
    return {
      run_id: runId.trim(),
      killed: false,
      reason: `failed to terminate process ${pid}`,
      status: String(manifest.status || 'unknown'),
    };
  }

  manifest.status = 'failed';
  manifest.updated_at = utcNowIso(nowMs);
  markUnfinishedTasksFailed(manifest, 'Stopped by user');
  atomicWriteJsonLocal(manifestPath, manifest);
  manifestCache.delete(manifestPath);
  return {
    run_id: runId.trim(),
    killed: true,
    pid,
    status: manifest.status,
  };
}

/**
 * Offline CLI fallback for replying to a `needs_input` task via `castrun reply`.
 * Strictly invokes the binary with `shell: false` and an argv array.
 *
 * @param {{
 *   homeDir?: string,
 *   origin?: string,
 *   runId: string,
 *   taskId: string,
 *   answer?: string,
 *   optionId?: string,
 *   castrunBin?: string,
 *   spawnImpl?: typeof spawn,
 *   timeoutMs?: number,
 * }} options
 * @returns {Promise<{ ok: boolean, fallback: 'cli', data?: any, error?: string }>}
 */
export function replyLocalTaskCli({
  homeDir,
  origin = 'local',
  runId,
  taskId,
  answer = '',
  optionId = '',
  castrunBin = '',
  spawnImpl = spawn,
  timeoutMs = 15000,
} = {}) {
  const cleanRunId = typeof runId === 'string' ? runId.trim() : '';
  const cleanTaskId = typeof taskId === 'string' ? taskId.trim() : '';
  const cleanOptionId = typeof optionId === 'string' ? optionId.trim() : '';
  const cleanAnswer = typeof answer === 'string' ? answer.trim() : '';

  if (!cleanRunId || !isSafeRunId(cleanRunId)) {
    return Promise.resolve({
      ok: false,
      fallback: 'cli',
      error: `Invalid or missing runId: ${String(runId || '')}`,
    });
  }
  if (!cleanTaskId) {
    return Promise.resolve({
      ok: false,
      fallback: 'cli',
      error: 'Missing taskId',
    });
  }
  if (!cleanOptionId && !cleanAnswer) {
    return Promise.resolve({
      ok: false,
      fallback: 'cli',
      error: 'Either optionId or answer is required',
    });
  }

  const normalizedOrigin = normalizeLocalOrigin(origin);
  const effectiveOrigin = normalizedOrigin === 'unknown' ? 'local' : normalizedOrigin;

  const argv = [
    'reply',
    cleanRunId,
    cleanTaskId,
    ...(cleanOptionId ? ['--option', cleanOptionId] : []),
    ...(cleanAnswer ? ['--answer', cleanAnswer] : []),
    '--origin',
    effectiveOrigin,
    '--detach',
    '--json',
  ];

  const bin =
    (typeof castrunBin === 'string' && castrunBin.trim()) ||
    (process.env.CASTRUN_BIN && process.env.CASTRUN_BIN.trim()) ||
    'castrun';

  const env = {
    ...process.env,
    ...(homeDir ? { CASTRUN_HOME: path.resolve(String(homeDir)) } : {}),
    PYTHONUTF8: '1',
  };

  const effectiveTimeout =
    Number.isFinite(Number(timeoutMs)) && Number(timeoutMs) > 0 ? Number(timeoutMs) : 15000;

  return new Promise((resolve) => {
    let child;
    try {
      child = spawnImpl(bin, argv, {
        env,
        stdio: ['ignore', 'pipe', 'pipe'],
        shell: false,
      });
    } catch (err) {
      resolve({
        ok: false,
        fallback: 'cli',
        error: err instanceof Error ? err.message : String(err),
      });
      return;
    }

    let settled = false;
    let stdout = '';
    let stderr = '';

    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(result);
    };

    const timer = setTimeout(() => {
      try {
        child.kill?.('SIGTERM');
      } catch (_killErr) {
        // ignore
      }
      finish({
        ok: false,
        fallback: 'cli',
        error: `castrun reply timed out after ${effectiveTimeout}ms`,
      });
    }, effectiveTimeout);
    if (typeof timer.unref === 'function') {
      timer.unref();
    }

    if (child.stdout && typeof child.stdout.on === 'function') {
      child.stdout.on('data', (chunk) => {
        stdout += Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk || '');
      });
    }
    if (child.stderr && typeof child.stderr.on === 'function') {
      child.stderr.on('data', (chunk) => {
        stderr += Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk || '');
      });
    }

    child.once?.('error', (err) => {
      finish({
        ok: false,
        fallback: 'cli',
        error: err instanceof Error ? err.message : String(err),
      });
    });

    child.once?.('close', (code) => {
      const trimmedOut = stdout.trim();
      const trimmedErr = stderr.trim();
      let parsed = null;
      if (trimmedOut) {
        try {
          parsed = JSON.parse(trimmedOut);
        } catch (_parseErr) {
          parsed = null;
        }
      }

      if (code === 0) {
        finish({
          ok: true,
          fallback: 'cli',
          data: parsed !== null ? parsed : { raw: trimmedOut },
        });
        return;
      }

      const errMsg =
        (parsed && typeof parsed === 'object' && typeof parsed.error === 'string' && parsed.error.trim()) ||
        trimmedErr ||
        trimmedOut ||
        `castrun reply exited with code ${code}`;
      finish({
        ok: false,
        fallback: 'cli',
        error: errMsg,
      });
    });
  });
}
