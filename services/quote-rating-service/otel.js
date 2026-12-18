'use strict';

// Preloaded with `node --require ./otel.js server.js` so instrumentation is in place before any
// other module loads. Resolution rules: docs/ARCHITECTURE.md §6.2-6.4.
//   * Metrics (quotes.generated, quotes.premium) are exported whenever the target is not `none`.
//   * Traces / auto-instrumentation only when OTEL_AUTO_INSTRUMENTATION=true.

const { startOtel } = require('./lib/otel-sdk');

module.exports = startOtel({ serviceName: 'quote-rating-service', enableMetrics: true });
