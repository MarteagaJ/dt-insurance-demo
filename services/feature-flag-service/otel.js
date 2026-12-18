'use strict';

// Preloaded with `node --require ./otel.js server.js`. Resolution rules: docs/ARCHITECTURE.md §6.2-6.4.
// The flag service exports no custom metrics; traces / auto-instrumentation are installed only when
// OTEL_AUTO_INSTRUMENTATION=true (OneAgent covers traces otherwise).

const { startOtel } = require('./lib/otel-sdk');

module.exports = startOtel({ serviceName: 'feature-flag-service', enableMetrics: false });
