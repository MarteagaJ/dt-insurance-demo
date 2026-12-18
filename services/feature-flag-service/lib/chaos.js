'use strict';

// Optional scheduled chaos: CHAOS_SCHEDULE is a JSON array such as
//   [{"key":"claims.errorRate","everyMinutes":240,"durationMinutes":15}]
// Optional per entry: "offsetMinutes" (delay before the first run, default = everyMinutes) and
// "params" (merged into the flag's params when it is enabled).
// A scheduled run is skipped when the flag is already enabled (for example by a presenter), and the
// schedule only disables flags it enabled itself.

const log = require('./logger');

function parseSchedule(raw, store) {
  if (!raw || !raw.trim()) return [];
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    log.error('CHAOS_SCHEDULE is not valid JSON; scheduled chaos disabled', { error: err.message });
    return [];
  }
  if (!Array.isArray(parsed)) {
    log.error('CHAOS_SCHEDULE must be a JSON array; scheduled chaos disabled');
    return [];
  }
  const entries = [];
  for (const e of parsed) {
    const every = Number(e?.everyMinutes);
    const duration = Number(e?.durationMinutes);
    const offset = e?.offsetMinutes === undefined ? every : Number(e.offsetMinutes);
    if (!e || !store.get(e.key)) {
      log.warn('CHAOS_SCHEDULE entry ignored: unknown flag key', { entry: e });
      continue;
    }
    if (!(every > 0) || !(duration > 0) || duration >= every || !(offset >= 0)) {
      log.warn('CHAOS_SCHEDULE entry ignored: need everyMinutes > durationMinutes > 0 and offsetMinutes >= 0', { entry: e });
      continue;
    }
    entries.push({
      key: e.key,
      everyMinutes: every,
      durationMinutes: duration,
      offsetMinutes: offset,
      params: e.params && typeof e.params === 'object' ? e.params : undefined,
    });
  }
  return entries;
}

class ChaosScheduler {
  constructor(store, raw = process.env.CHAOS_SCHEDULE) {
    this.store = store;
    this.entries = parseSchedule(raw, store).map((e) => ({ ...e, nextRunAt: null, activeUntil: null, lastRunAt: null }));
    this.timers = [];
  }

  start() {
    if (!this.entries.length) {
      log.info('scheduled chaos off (CHAOS_SCHEDULE not set)');
      return;
    }
    for (const entry of this.entries) {
      const first = entry.offsetMinutes * 60000;
      entry.nextRunAt = new Date(Date.now() + first).toISOString();
      const t = setTimeout(() => {
        this._run(entry);
        const i = setInterval(() => this._run(entry), entry.everyMinutes * 60000);
        i.unref();
        this.timers.push(i);
      }, first);
      t.unref();
      this.timers.push(t);
    }
    log.info('scheduled chaos on', { schedule: this.status() });
  }

  _run(entry) {
    entry.nextRunAt = new Date(Date.now() + entry.everyMinutes * 60000).toISOString();
    const flag = this.store.get(entry.key);
    if (!flag) return;
    if (flag.enabled) {
      log.info(`scheduled chaos skipped: ${entry.key} is already enabled`, { 'feature_flag.key': entry.key });
      return;
    }
    entry.lastRunAt = new Date().toISOString();
    entry.activeUntil = new Date(Date.now() + entry.durationMinutes * 60000).toISOString();
    log.info(`scheduled chaos: enabling ${entry.key} for ${entry.durationMinutes} min`, { 'feature_flag.key': entry.key });
    const result = this.store.update(entry.key, { enabled: true, ...(entry.params ? { params: entry.params } : {}) }, 'schedule');
    const enabledAt = result && result.flag.updatedAt;
    const t = setTimeout(() => {
      entry.activeUntil = null;
      const current = this.store.get(entry.key);
      // Only undo our own change: if someone touched the flag meanwhile, leave it to them.
      if (current && current.enabled && current.updatedAt === enabledAt) {
        log.info(`scheduled chaos: disabling ${entry.key}`, { 'feature_flag.key': entry.key });
        this.store.update(entry.key, { enabled: false }, 'schedule');
      }
    }, entry.durationMinutes * 60000);
    t.unref();
    this.timers.push(t);
  }

  status() {
    return this.entries.map(({ key, everyMinutes, durationMinutes, offsetMinutes, nextRunAt, activeUntil, lastRunAt }) => ({
      key,
      everyMinutes,
      durationMinutes,
      offsetMinutes,
      nextRunAt,
      activeUntil,
      lastRunAt,
    }));
  }

  stop() {
    for (const t of this.timers) clearTimeout(t);
    this.timers = [];
  }
}

module.exports = { ChaosScheduler, parseSchedule };
