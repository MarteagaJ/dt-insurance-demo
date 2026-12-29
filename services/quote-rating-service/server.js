'use strict';

// quote-rating-service: Lakeside Mutual premium rating engine (docs/ARCHITECTURE.md §1, §4, §5.3).

const express = require('express');
const api = require('@opentelemetry/api');
const log = require('./lib/logger');
const { FlagClient } = require('./lib/flag-client');
const { rateQuote, ValidationError } = require('./lib/rating');
const { lookupCustomer } = require('./lib/customer-core');
const otel = require('./otel'); // already loaded via --require; cached module gives access to shutdown()

const SERVICE_NAME = 'quote-rating-service';
const PORT = Number(process.env.PORT) || 8210;
const CPU_SPIKE_FLAG = 'quote.cpuSpike';
const CPU_SPIKE_DEFAULT_ITERATIONS = 5e7;
const CPU_SPIKE_MAX_ITERATIONS = 2e9;

// --- telemetry -------------------------------------------------------------------------------
const meter = api.metrics.getMeter(SERVICE_NAME, require('./package.json').version);
const quotesGenerated = meter.createCounter('quotes.generated', {
  description: 'Number of insurance quotes generated',
  unit: '{quote}',
});
const quotesPremium = meter.createHistogram('quotes.premium', {
  description: 'Annual premium of generated quotes',
  unit: '{currency}',
  advice: { explicitBucketBoundaries: [100, 250, 500, 750, 1000, 1500, 2000, 3000, 5000, 7500, 10000, 20000] },
});

const flags = new FlagClient();

// --- problem pattern: quote.cpuSpike ----------------------------------------------------------
// A deliberately synchronous "actuarial simulation" that blocks the Node event loop for every
// request it runs in. Kept as a named function so CPU profiles show a meaningful hotspot.
function runActuarialSimulation(iterations) {
  let acc = 0;
  for (let i = 1; i <= iterations; i += 1) {
    acc += Math.sqrt(i) * Math.sin(i) * Math.log(i + 1);
  }
  return acc;
}

function applyProblemPatterns(req) {
  const params = flags.activeParams(CPU_SPIKE_FLAG);
  if (!params) return;
  let iterations = Number(params.iterations);
  if (!Number.isFinite(iterations) || iterations <= 0) iterations = CPU_SPIKE_DEFAULT_ITERATIONS;
  iterations = Math.min(Math.floor(iterations), CPU_SPIKE_MAX_ITERATIONS);
  const started = process.hrtime.bigint();
  flags.markPatternActive(CPU_SPIKE_FLAG, { iterations, 'http.route': req.route?.path });
  runActuarialSimulation(iterations);
  req.log.cpuSpikeMs = Number(process.hrtime.bigint() - started) / 1e6;
}

function recordQuote(quote, channel) {
  const attrs = { product: quote.product, 'quote.channel': channel };
  quotesGenerated.add(1, attrs);
  quotesPremium.record(quote.annualPremium, attrs);
}

// Business context of a generated quote, as span attributes and fields on the request log line. The service sends
// no business events itself: Dynatrace captures them from these spans and logs (OneAgent capture rules or OpenPipeline
// extraction), see docs/ARCHITECTURE.md §6.5.
function describeQuote(req, quote, channel, extra = {}) {
  const fields = {
    'quote.id': quote.quoteId,
    'quote.channel': channel,
    'quote.product': quote.product,
    'quote.insurance_type': quote.insuranceType,
    'quote.monthly_premium': quote.monthlyPremium,
    'quote.annual_premium': quote.annualPremium,
    'quote.currency': quote.currency,
    'quote.risk_score': quote.riskScore,
    'quote.risk_band': quote.riskBand,
    'quote.coverage_amount': quote.coverageAmount,
    'quote.deductible': quote.deductible,
    'quote.age_band': quote.ageBand,
    'quote.territory': quote.territory,
    ...extra,
  };
  for (const key of Object.keys(fields)) {
    if (fields[key] === undefined || fields[key] === null) delete fields[key];
  }
  const span = api.trace.getActiveSpan();
  if (span) span.setAttributes(fields);
  req.log.quote = fields;
}

// --- app -------------------------------------------------------------------------------------
const app = express();
app.disable('x-powered-by');
app.set('trust proxy', true);
app.use(express.json({ limit: '64kb' }));

// Request logging (health checks are skipped to keep logs readable).
app.use((req, res, next) => {
  const started = process.hrtime.bigint();
  req.log = {};
  res.on('finish', () => {
    if (req.path === '/health') return;
    const durationMs = Number(process.hrtime.bigint() - started) / 1e6;
    const level = res.statusCode >= 500 ? 'error' : res.statusCode >= 400 ? 'warn' : 'info';
    log[level](`${req.method} ${req.originalUrl} ${res.statusCode} ${durationMs.toFixed(1)}ms`, {
      'http.method': req.method,
      'http.route': req.route?.path,
      'http.status_code': res.statusCode,
      'duration_ms': Math.round(durationMs * 10) / 10,
      ...(req.log.cpuSpikeMs !== undefined ? { 'feature_flag.key': CPU_SPIKE_FLAG, cpu_spike_ms: Math.round(req.log.cpuSpikeMs) } : {}),
      ...(req.log.quote || {}),
    });
  });
  next();
});

app.get('/health', (req, res) => {
  res.json({ status: 'ok' });
});

// Instant estimate: GET /api/quotes/estimate?product&age&postalCode&coverage[&deductible&existingPolicies&insuranceType]
app.get('/api/quotes/estimate', (req, res, next) => {
  try {
    applyProblemPatterns(req);
    const q = req.query;
    const quote = rateQuote({
      product: q.product,
      insuranceType: q.insuranceType,
      age: q.age,
      postalCode: q.postalCode,
      coverageAmount: q.coverage ?? q.coverageAmount,
      deductible: q.deductible,
      existingPolicies: q.existingPolicies,
    });
    recordQuote(quote, 'estimate');
    describeQuote(req, quote, 'estimate');
    res.json(quote);
  } catch (err) {
    next(err);
  }
});

// Full rating: POST /api/quotes/rate {customerId?, product, insuranceType?, coverageAmount, deductible, age?, postalCode?}
app.post('/api/quotes/rate', async (req, res, next) => {
  try {
    const body = req.body && typeof req.body === 'object' ? req.body : {};
    let { age, postalCode } = body;
    let customerData = 'not-requested';
    if (body.customerId && (age === undefined || age === null || age === '' || !postalCode)) {
      const customer = await lookupCustomer(body.customerId);
      customerData = customer ? 'customer-core' : 'unavailable';
      if (customer) {
        if ((age === undefined || age === null || age === '') && customer.age !== undefined) age = customer.age;
        if (!postalCode && customer.postalCode) postalCode = customer.postalCode;
      }
    }
    applyProblemPatterns(req);
    const quote = rateQuote({
      product: body.product,
      insuranceType: body.insuranceType,
      age,
      postalCode,
      coverageAmount: body.coverageAmount,
      deductible: body.deductible,
      existingPolicies: body.existingPolicies,
    });
    if (body.customerId) quote.customerId = String(body.customerId);
    recordQuote(quote, 'rate');
    describeQuote(req, quote, 'rate', {
      'customer.id': body.customerId ? String(body.customerId) : undefined,
      'quote.customer_data': customerData,
    });
    res.json(quote);
  } catch (err) {
    next(err);
  }
});

app.use((req, res) => {
  res.status(404).json({ error: 'not found', path: req.path });
});

// eslint-disable-next-line no-unused-vars
app.use((err, req, res, next) => {
  if (err instanceof ValidationError) {
    return res.status(400).json({ error: err.message });
  }
  if (err.type === 'entity.parse.failed') {
    return res.status(400).json({ error: 'invalid JSON body' });
  }
  log.error('unhandled error while rating', { error: err, 'http.route': req.route?.path });
  const span = api.trace.getActiveSpan();
  if (span) {
    span.recordException(err);
    span.setStatus({ code: api.SpanStatusCode.ERROR, message: err.message });
  }
  return res.status(500).json({ error: 'internal error' });
});

flags.start();

const server = app.listen(PORT, () => {
  log.info(`${SERVICE_NAME} listening on port ${PORT}`, {
    port: PORT,
    'service.version': process.env.APP_VERSION || require('./package.json').version,
    'deployment.environment': process.env.DEPLOYMENT_ENV || 'demo',
    'otel.target': otel.target,
  });
});

let shuttingDown = false;
async function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  log.info(`received ${signal}, shutting down`);
  flags.stop();
  server.close();
  const force = setTimeout(() => process.exit(0), 5000);
  force.unref();
  await Promise.allSettled([otel.shutdown()]);
  process.exit(0);
}
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('SIGINT', () => shutdown('SIGINT'));
