'use strict';

// feature-flag-service: feature flags + problem-pattern control panel (docs/ARCHITECTURE.md §5).

const path = require('node:path');
const express = require('express');
const log = require('./lib/logger');
const { FlagStore } = require('./lib/flag-store');
const { DynatraceEvents } = require('./lib/dt-events');
const { ChaosScheduler } = require('./lib/chaos');
const otel = require('./otel'); // already loaded via --require; cached module gives access to shutdown()

const SERVICE_NAME = 'feature-flag-service';
const PORT = Number(process.env.PORT) || 8200;

const store = new FlagStore({
  seedFile: process.env.FLAG_SEED_FILE || path.join(__dirname, 'flags.json'),
  stateFile: process.env.FLAG_STATE_FILE,
});
const events = new DynatraceEvents();
store.on('change', ({ flag, trigger }) => events.flagChanged(flag, trigger));
const chaos = new ChaosScheduler(store);

const app = express();
app.disable('x-powered-by');
app.use(express.json({ limit: '32kb' }));

// Read-only CORS so frontends served from other origins (local dev) can read flags.
app.use('/api/flags', (req, res, next) => {
  if (req.method === 'GET') res.set('Access-Control-Allow-Origin', '*');
  next();
});

app.use((req, res, next) => {
  const started = process.hrtime.bigint();
  res.on('finish', () => {
    // Polling (GET /api/flags, the UI refresh) and health checks are too chatty to log.
    if (req.method === 'GET' && req.path !== '/') {
      if (res.statusCode < 400) return;
    }
    const durationMs = Number(process.hrtime.bigint() - started) / 1e6;
    log[res.statusCode >= 500 ? 'error' : res.statusCode >= 400 ? 'warn' : 'info'](
      `${req.method} ${req.originalUrl} ${res.statusCode} ${durationMs.toFixed(1)}ms`,
      { 'http.method': req.method, 'http.status_code': res.statusCode, duration_ms: Math.round(durationMs * 10) / 10 },
    );
  });
  next();
});

app.get('/health', (req, res) => res.json({ status: 'ok' }));

app.get('/api/flags', (req, res) => {
  res.set('Cache-Control', 'no-store');
  res.json({ flags: store.list(), updatedAt: store.updatedAt });
});

app.post('/api/flags/reset', (req, res) => {
  const changed = store.reset('reset');
  res.json({ reset: changed, flags: store.list(), updatedAt: store.updatedAt });
});

app.get('/api/flags/:key', (req, res) => {
  const flag = store.get(req.params.key);
  if (!flag) return res.status(404).json({ error: `unknown flag ${req.params.key}` });
  res.set('Cache-Control', 'no-store');
  return res.json(flag);
});

app.put('/api/flags/:key', (req, res) => {
  const body = req.body && typeof req.body === 'object' ? req.body : {};
  try {
    const result = store.update(req.params.key, { enabled: body.enabled, params: body.params }, 'manual');
    if (!result) return res.status(404).json({ error: `unknown flag ${req.params.key}` });
    return res.json(result.flag);
  } catch (err) {
    return res.status(err.status || 500).json({ error: err.message });
  }
});

app.get('/api/events/recent', (req, res) => {
  res.set('Cache-Control', 'no-store');
  res.json({ dynatrace: events.status(), events: events.list() });
});

// Extra (not in the contract): everything the control panel needs besides the flags themselves.
app.get('/api/status', (req, res) => {
  res.set('Cache-Control', 'no-store');
  const defaults = {};
  for (const f of store.list()) defaults[f.key] = store.defaults(f.key);
  res.json({
    service: SERVICE_NAME,
    version: process.env.APP_VERSION || require('./package.json').version,
    environment: process.env.DEPLOYMENT_ENV || 'demo',
    dynatrace: events.status(),
    persistence: store.stateFile ? { file: store.stateFile } : null,
    chaosSchedule: chaos.status(),
    defaults,
  });
});

app.use(express.static(path.join(__dirname, 'public'), { index: 'index.html', maxAge: 0 }));

app.use((req, res) => res.status(404).json({ error: 'not found', path: req.path }));

// eslint-disable-next-line no-unused-vars
app.use((err, req, res, next) => {
  if (err.type === 'entity.parse.failed') return res.status(400).json({ error: 'invalid JSON body' });
  log.error('unhandled error', { error: err });
  return res.status(500).json({ error: 'internal error' });
});

const server = app.listen(PORT, () => {
  log.info(`${SERVICE_NAME} listening on port ${PORT}`, { port: PORT, 'otel.target': otel.target });
  chaos.start();
});

let shuttingDown = false;
async function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  log.info(`received ${signal}, shutting down`);
  chaos.stop();
  server.close();
  const force = setTimeout(() => process.exit(0), 5000);
  force.unref();
  await otel.shutdown();
  process.exit(0);
}
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('SIGINT', () => shutdown('SIGINT'));
