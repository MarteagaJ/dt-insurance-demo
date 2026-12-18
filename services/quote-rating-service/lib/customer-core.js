'use strict';

// Optional customer lookup against customer-core (GET /customers/{id}).
// customer-core's APIKeyAuthenticationManager expects `Authorization: Bearer <key>`; CUSTOMERCORE_APIKEY
// holds the bare key (upstream default b318ad736c6c844b), so the "Bearer " prefix is added unless the
// variable already contains it. Short timeout, small cache, fail-soft (returns null on any problem).

const log = require('./logger');

const BASE_URL = (process.env.CUSTOMERCORE_BASEURL || 'http://customer-core:8110').replace(/\/+$/, '');
const API_KEY = (process.env.CUSTOMERCORE_APIKEY || 'b318ad736c6c844b').trim();
const AUTH_HEADER = /^bearer\s/i.test(API_KEY) ? API_KEY : `Bearer ${API_KEY}`;
const TIMEOUT_MS = Number(process.env.CUSTOMERCORE_TIMEOUT_MS) || 1500;
const CACHE_TTL_MS = 5 * 60 * 1000;
const CACHE_MAX = 500;

const cache = new Map(); // customerId -> { at, value }

function ageFromBirthday(birthday, now = new Date()) {
  if (birthday === undefined || birthday === null || birthday === '') return undefined;
  const d = typeof birthday === 'number' ? new Date(birthday) : new Date(String(birthday));
  if (Number.isNaN(d.getTime())) return undefined;
  let age = now.getUTCFullYear() - d.getUTCFullYear();
  const m = now.getUTCMonth() - d.getUTCMonth();
  if (m < 0 || (m === 0 && now.getUTCDate() < d.getUTCDate())) age -= 1;
  return age >= 0 && age < 130 ? age : undefined;
}

/** Returns { customerId, age, postalCode } or null. Never throws. */
async function lookupCustomer(customerId) {
  if (!customerId || !/^[A-Za-z0-9_-]{1,64}$/.test(String(customerId))) return null;
  const id = String(customerId);
  const hit = cache.get(id);
  if (hit && Date.now() - hit.at < CACHE_TTL_MS) return hit.value;
  try {
    const res = await fetch(`${BASE_URL}/customers/${encodeURIComponent(id)}?fields=birthday,postalCode`, {
      headers: { authorization: AUTH_HEADER, accept: 'application/json' },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (!res.ok) {
      log.warn('customer-core lookup failed; rating without customer data', { 'customer.id': id, 'http.status_code': res.status });
      return null;
    }
    const body = await res.json();
    const customer = Array.isArray(body.customers) ? body.customers[0] : body;
    if (!customer) return null;
    const value = {
      customerId: id,
      age: ageFromBirthday(customer.birthday),
      postalCode: customer.postalCode || undefined,
    };
    if (cache.size >= CACHE_MAX) cache.delete(cache.keys().next().value);
    cache.set(id, { at: Date.now(), value });
    return value;
  } catch (err) {
    log.warn('customer-core unreachable; rating without customer data', { 'customer.id': id, error: err.message });
    return null;
  }
}

module.exports = { lookupCustomer, ageFromBirthday };
