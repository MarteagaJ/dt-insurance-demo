'use strict';

// In-memory flag store seeded from flags.json, optionally persisted to FLAG_STATE_FILE.

const fs = require('node:fs');
const path = require('node:path');
const EventEmitter = require('node:events');
const log = require('./logger');

class FlagStore extends EventEmitter {
  constructor({ seedFile, stateFile }) {
    super();
    this.seedFile = seedFile;
    this.stateFile = stateFile || null;
    this.flags = new Map();
    this.updatedAt = new Date().toISOString();
    this._load();
  }

  _load() {
    const seed = JSON.parse(fs.readFileSync(this.seedFile, 'utf8'));
    const now = new Date().toISOString();
    for (const f of seed) {
      this.flags.set(f.key, {
        key: f.key,
        enabled: Boolean(f.enabled),
        service: f.service,
        problemType: f.problemType,
        description: f.description,
        params: { ...(f.params || {}) },
        defaultParams: { ...(f.params || {}) },
        updatedAt: now,
      });
    }

    if (this.stateFile && fs.existsSync(this.stateFile)) {
      try {
        const state = JSON.parse(fs.readFileSync(this.stateFile, 'utf8'));
        let restored = 0;
        for (const s of state.flags || []) {
          const flag = this.flags.get(s.key);
          if (!flag) continue; // flag removed from the catalogue
          flag.enabled = Boolean(s.enabled);
          flag.params = { ...flag.params, ...(s.params || {}) };
          if (s.updatedAt) flag.updatedAt = s.updatedAt;
          restored += 1;
        }
        if (state.updatedAt) this.updatedAt = state.updatedAt;
        log.info('restored flag state', { file: this.stateFile, flags: restored });
      } catch (err) {
        log.warn('could not read FLAG_STATE_FILE; starting from seed', { file: this.stateFile, error: err.message });
      }
    }
    log.info('flag catalogue loaded', {
      flags: this.flags.size,
      enabled: [...this.flags.values()].filter((f) => f.enabled).map((f) => f.key),
      persistence: this.stateFile || 'memory only',
    });
  }

  _persist() {
    if (!this.stateFile) return;
    try {
      fs.mkdirSync(path.dirname(this.stateFile), { recursive: true });
      const tmp = `${this.stateFile}.tmp`;
      const data = {
        updatedAt: this.updatedAt,
        flags: [...this.flags.values()].map(({ key, enabled, params, updatedAt }) => ({ key, enabled, params, updatedAt })),
      };
      fs.writeFileSync(tmp, JSON.stringify(data, null, 2));
      fs.renameSync(tmp, this.stateFile);
    } catch (err) {
      log.warn('could not persist flag state', { file: this.stateFile, error: err.message });
    }
  }

  static publicView(flag) {
    const { defaultParams, ...rest } = flag;
    return { ...rest, params: { ...flag.params } };
  }

  list() {
    return [...this.flags.values()].map((f) => FlagStore.publicView(f));
  }

  get(key) {
    const f = this.flags.get(key);
    return f ? FlagStore.publicView(f) : null;
  }

  defaults(key) {
    const f = this.flags.get(key);
    return f ? { ...f.defaultParams } : null;
  }

  /**
   * Update a flag. Params are merged; numeric params stay numeric.
   * Returns { flag, changed } or null for an unknown key. Throws on invalid input.
   */
  update(key, { enabled, params }, trigger = 'manual') {
    const flag = this.flags.get(key);
    if (!flag) return null;
    if (enabled !== undefined && typeof enabled !== 'boolean') {
      throw Object.assign(new Error('"enabled" must be a boolean'), { status: 400 });
    }
    if (params !== undefined && (params === null || typeof params !== 'object' || Array.isArray(params))) {
      throw Object.assign(new Error('"params" must be an object'), { status: 400 });
    }
    if (enabled === undefined && params === undefined) {
      throw Object.assign(new Error('body must contain "enabled" and/or "params"'), { status: 400 });
    }

    const nextParams = { ...flag.params };
    for (const [k, v] of Object.entries(params || {})) {
      if (typeof flag.defaultParams[k] === 'number') {
        const n = typeof v === 'number' ? v : Number(v);
        if (!Number.isFinite(n) || n < 0) {
          throw Object.assign(new Error(`param "${k}" must be a non-negative number`), { status: 400 });
        }
        nextParams[k] = n;
      } else {
        nextParams[k] = v;
      }
    }
    const nextEnabled = enabled === undefined ? flag.enabled : enabled;
    const changed = nextEnabled !== flag.enabled || JSON.stringify(nextParams) !== JSON.stringify(flag.params);
    if (changed) {
      const previous = FlagStore.publicView(flag);
      flag.enabled = nextEnabled;
      flag.params = nextParams;
      flag.updatedAt = new Date().toISOString();
      this.updatedAt = flag.updatedAt;
      this._persist();
      const current = FlagStore.publicView(flag);
      log.info(`feature flag ${key} changed: enabled=${current.enabled} params=${JSON.stringify(current.params)}`, {
        'feature_flag.key': key,
        'feature_flag.enabled': current.enabled,
        trigger,
      });
      this.emit('change', { flag: current, previous, trigger });
    }
    return { flag: FlagStore.publicView(flag), changed };
  }

  /** Disable every flag. Returns the keys that changed. */
  reset(trigger = 'reset') {
    const changed = [];
    for (const flag of this.flags.values()) {
      if (flag.enabled) {
        this.update(flag.key, { enabled: false }, trigger);
        changed.push(flag.key);
      }
    }
    return changed;
  }
}

module.exports = { FlagStore };
