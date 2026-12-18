/*
Feature-flag client (docs/ARCHITECTURE.md section 5.2): polls GET {FLAG_SERVICE_URL}/api/flags every
FLAG_POLL_INTERVAL_SECONDS seconds, caches the flags and fails open (an unreachable flag service means
"all flags disabled"). State changes are logged as
  feature flag <key> changed: enabled=<bool> params=<json>
*/
const logger = require('./logger')

class FeatureFlags {
  constructor(options = {}) {
    const baseUrl = (options.url || process.env.FLAG_SERVICE_URL || 'http://localhost:8200').replace(/\/+$/, '')
    this.flagsUrl = `${baseUrl}/api/flags`
    const seconds = Number(options.intervalSeconds || process.env.FLAG_POLL_INTERVAL_SECONDS || 5)
    this.intervalMs = Math.max(1, Number.isFinite(seconds) ? seconds : 5) * 1000
    this.flags = new Map()
    this.listeners = []
    this.reachable = true
    this.timer = null
  }

  start() {
    const tick = () => {
      this.poll().finally(() => {
        this.timer = setTimeout(tick, this.intervalMs)
        this.timer.unref()
      })
    }
    tick()
  }

  onChange(listener) {
    this.listeners.push(listener)
  }

  isEnabled(key) {
    const flag = this.flags.get(key)
    return Boolean(flag && flag.enabled)
  }

  intParam(key, name, defaultValue) {
    const flag = this.flags.get(key)
    if (!flag || !flag.params || typeof flag.params !== 'object') {
      return defaultValue
    }
    const value = Number(flag.params[name])
    return Number.isFinite(value) ? Math.trunc(value) : defaultValue
  }

  async poll() {
    let body
    try {
      const response = await fetch(this.flagsUrl, { signal: AbortSignal.timeout(3000) })
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }
      body = await response.json()
    } catch (error) {
      if (this.reachable) {
        logger.warn(`Feature flag service at ${this.flagsUrl} is not reachable (${error.message}); treating all flags as disabled`)
        this.reachable = false
      }
      for (const [key, flag] of this.flags) {
        this.update(key, { enabled: false, params: flag.params })
      }
      return
    }

    if (!this.reachable) {
      logger.info(`Feature flag service at ${this.flagsUrl} is reachable again`)
      this.reachable = true
    }

    const flags = body && Array.isArray(body.flags) ? body.flags : []
    const seen = new Set()
    for (const flag of flags) {
      if (!flag || typeof flag.key !== 'string') {
        continue
      }
      seen.add(flag.key)
      this.update(flag.key, { enabled: flag.enabled === true, params: flag.params || {} })
    }
    for (const [key, flag] of this.flags) {
      if (!seen.has(key)) {
        this.update(key, { enabled: false, params: flag.params })
      }
    }
  }

  update(key, state) {
    const previous = this.flags.get(key)
    this.flags.set(key, state)
    const paramsJson = JSON.stringify(state.params || {})
    const changed = previous
      ? previous.enabled !== state.enabled || JSON.stringify(previous.params || {}) !== paramsJson
      : state.enabled
    if (changed) {
      logger.info(`feature flag ${key} changed: enabled=${state.enabled} params=${paramsJson}`)
      for (const listener of this.listeners) {
        try {
          listener(key, state)
        } catch (error) {
          logger.error(`Feature flag listener failed: ${error.message}`)
        }
      }
    }
  }
}

module.exports = FeatureFlags
