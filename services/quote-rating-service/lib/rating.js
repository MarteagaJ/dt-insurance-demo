'use strict';

// Lakeside Mutual rating engine.
//
// annualPremium = baseRate(product)
//               × coverageFactor   (coverage relative to the product's reference coverage)
//               × ageFactor        (age band table per product)
//               × territoryFactor  (postal code hashed into one of 8 rating territories)
//               × deductibleCredit (higher deductible → lower premium)
//               × multiPolicyDiscount
// subject to a per-product minimum premium. Monthly premium = annual / 12 × 1.02 (instalment loading).

const crypto = require('node:crypto');

const CURRENCY = (process.env.QUOTE_CURRENCY || 'CHF').toUpperCase();

const PRODUCTS = {
  auto: {
    label: 'Car Insurance',
    baseRate: 780,
    referenceCoverage: 50000,
    coverageElasticity: 0.55,
    defaultCoverage: 50000,
    defaultDeductible: 500,
    referenceDeductible: 500,
    deductibleElasticity: 0.15,
    minimumPremium: 240,
    ageBands: [
      { max: 20, band: '16-20', factor: 2.1 },
      { max: 24, band: '21-24', factor: 1.65 },
      { max: 29, band: '25-29', factor: 1.2 },
      { max: 44, band: '30-44', factor: 1.0 },
      { max: 59, band: '45-59', factor: 0.92 },
      { max: 69, band: '60-69', factor: 1.04 },
      { max: 200, band: '70+', factor: 1.32 },
    ],
  },
  home: {
    label: 'Home Insurance',
    baseRate: 520,
    referenceCoverage: 300000,
    coverageElasticity: 0.85,
    defaultCoverage: 300000,
    defaultDeductible: 1000,
    referenceDeductible: 1000,
    deductibleElasticity: 0.12,
    minimumPremium: 180,
    ageBands: [
      { max: 24, band: 'under 25', factor: 1.18 },
      { max: 34, band: '25-34', factor: 1.06 },
      { max: 49, band: '35-49', factor: 1.0 },
      { max: 64, band: '50-64', factor: 0.96 },
      { max: 200, band: '65+', factor: 0.94 },
    ],
  },
  life: {
    label: 'Life Insurance',
    baseRate: 310,
    referenceCoverage: 250000,
    coverageElasticity: 1.0,
    defaultCoverage: 250000,
    defaultDeductible: 0,
    referenceDeductible: 0,
    deductibleElasticity: 0,
    minimumPremium: 120,
    ageBands: [
      { max: 29, band: 'under 30', factor: 0.62 },
      { max: 39, band: '30-39', factor: 0.85 },
      { max: 49, band: '40-49', factor: 1.35 },
      { max: 59, band: '50-59', factor: 2.4 },
      { max: 69, band: '60-69', factor: 4.3 },
      { max: 200, band: '70+', factor: 7.8 },
    ],
  },
  health: {
    label: 'Health Insurance',
    baseRate: 3600,
    referenceCoverage: 100000,
    coverageElasticity: 0.35,
    defaultCoverage: 100000,
    defaultDeductible: 1500,
    referenceDeductible: 1500,
    deductibleElasticity: 0.1,
    minimumPremium: 1200,
    ageBands: [
      { max: 25, band: 'under 26', factor: 0.72 },
      { max: 39, band: '26-39', factor: 0.9 },
      { max: 49, band: '40-49', factor: 1.08 },
      { max: 59, band: '50-59', factor: 1.42 },
      { max: 69, band: '60-69', factor: 1.85 },
      { max: 200, band: '70+', factor: 2.35 },
    ],
  },
};

// Eight rating territories. Factors per product reflect typical loss experience:
// dense cities → more motor claims, lakeside/alpine → more property and natural-hazard claims.
const TERRITORIES = [
  { code: 'T1', name: 'Urban core', auto: 1.38, home: 1.12, life: 1.02, health: 1.08 },
  { code: 'T2', name: 'Inner suburbs', auto: 1.18, home: 1.04, life: 1.0, health: 1.04 },
  { code: 'T3', name: 'Outer suburbs', auto: 1.0, home: 0.97, life: 0.99, health: 1.0 },
  { code: 'T4', name: 'Lakeside', auto: 0.96, home: 1.28, life: 0.97, health: 0.98 },
  { code: 'T5', name: 'Rural lowlands', auto: 0.86, home: 0.9, life: 1.0, health: 0.95 },
  { code: 'T6', name: 'Alpine', auto: 1.08, home: 1.36, life: 1.03, health: 0.97 },
  { code: 'T7', name: 'Industrial corridor', auto: 1.12, home: 1.1, life: 1.04, health: 1.02 },
  { code: 'T8', name: 'Small towns', auto: 0.92, home: 0.94, life: 0.98, health: 0.96 },
];

const PRODUCT_ALIASES = {
  auto: 'auto',
  car: 'auto',
  motor: 'auto',
  vehicle: 'auto',
  'car insurance': 'auto',
  'auto insurance': 'auto',
  'motor insurance': 'auto',
  home: 'home',
  house: 'home',
  property: 'home',
  homeowners: 'home',
  household: 'home',
  'home insurance': 'home',
  'household insurance': 'home',
  life: 'life',
  'life insurance': 'life',
  health: 'health',
  'health insurance': 'health',
};

/** Map a product code or Lakeside insuranceType ("Car Insurance", ...) to a product key. */
function resolveProduct(product, insuranceType) {
  for (const candidate of [product, insuranceType]) {
    if (typeof candidate !== 'string' || !candidate.trim()) continue;
    const norm = candidate.trim().toLowerCase();
    if (PRODUCT_ALIASES[norm]) return PRODUCT_ALIASES[norm];
    // Loose match, e.g. "Comprehensive Car Insurance".
    if (/\b(car|auto|motor|vehicle)\b/.test(norm)) return 'auto';
    if (/\b(home|house|household|property)\b/.test(norm)) return 'home';
    if (/\blife\b/.test(norm)) return 'life';
    if (/\bhealth\b/.test(norm)) return 'health';
  }
  return null;
}

/** FNV-1a hash of the normalized postal code → territory. Deterministic across restarts. */
function territoryFor(postalCode) {
  const norm = String(postalCode || '').replace(/\s+/g, '').toUpperCase();
  if (!norm) return { ...TERRITORIES[2], assumed: true };
  let hash = 0x811c9dc5;
  for (let i = 0; i < norm.length; i += 1) {
    hash ^= norm.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return { ...TERRITORIES[hash % TERRITORIES.length], assumed: false };
}

function ageBandFor(productDef, age) {
  return productDef.ageBands.find((b) => age <= b.max) || productDef.ageBands[productDef.ageBands.length - 1];
}

const round2 = (n) => Math.round(n * 100) / 100;
const round4 = (n) => Math.round(n * 10000) / 10000;
const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));

class ValidationError extends Error {
  constructor(message) {
    super(message);
    this.name = 'ValidationError';
    this.status = 400;
  }
}

function toNumber(value, name, { min, max, integer = false } = {}) {
  if (value === undefined || value === null || value === '') return undefined;
  const n = Number(value);
  if (!Number.isFinite(n)) throw new ValidationError(`${name} must be a number`);
  if (integer && !Number.isInteger(n)) throw new ValidationError(`${name} must be an integer`);
  if (min !== undefined && n < min) throw new ValidationError(`${name} must be >= ${min}`);
  if (max !== undefined && n > max) throw new ValidationError(`${name} must be <= ${max}`);
  return n;
}

/**
 * Rate a quote.
 * @param {object} input { product, insuranceType, age, postalCode, coverageAmount, deductible, existingPolicies }
 * @returns quote object per the contract plus extra descriptive fields.
 */
function rateQuote(input) {
  const product = resolveProduct(input.product, input.insuranceType);
  if (!product) {
    throw new ValidationError(
      'unknown or missing product: use product=auto|home|life|health or a Lakeside insuranceType such as "Car Insurance"',
    );
  }
  const def = PRODUCTS[product];

  const ageInput = toNumber(input.age, 'age', { min: 16, max: 120 });
  const age = ageInput === undefined ? 40 : Math.floor(ageInput);
  const coverage = toNumber(input.coverageAmount, 'coverageAmount', { min: 1000, max: 20000000 }) ?? def.defaultCoverage;
  const deductible = toNumber(input.deductible, 'deductible', { min: 0, max: 100000 }) ?? def.defaultDeductible;
  const existingPolicies = toNumber(input.existingPolicies, 'existingPolicies', { min: 0, max: 50, integer: true }) ?? 0;

  const factors = [];

  // 1. Base rate
  factors.push({
    name: 'baseRate',
    value: def.baseRate,
    factor: 1,
    description: `Annual base rate for ${def.label} at ${CURRENCY} ${def.referenceCoverage.toLocaleString('en-US')} coverage`,
  });

  // 2. Coverage amount
  const coverageFactor = Math.pow(coverage / def.referenceCoverage, def.coverageElasticity);
  factors.push({
    name: 'coverageAmount',
    value: coverage,
    factor: round4(coverageFactor),
    description: `Coverage ${CURRENCY} ${coverage.toLocaleString('en-US')} relative to the reference amount`,
  });

  // 3. Age band
  const band = ageBandFor(def, age);
  factors.push({
    name: 'ageBand',
    value: band.band,
    factor: band.factor,
    description: ageInput === undefined ? `Age unknown, rated as ${age} (band ${band.band})` : `Applicant age ${age} (band ${band.band})`,
  });

  // 4. Territory from postal code
  const territory = territoryFor(input.postalCode);
  const territoryFactor = territory[product];
  factors.push({
    name: 'territory',
    value: `${territory.code} ${territory.name}`,
    factor: territoryFactor,
    description: territory.assumed
      ? 'Postal code unknown, rated in the reference territory'
      : `Postal code ${String(input.postalCode).trim()} is in territory ${territory.code} (${territory.name})`,
  });

  // 5. Deductible credit
  let deductibleFactor = 1;
  if (def.deductibleElasticity > 0) {
    const ratio = Math.max(deductible, 50) / def.referenceDeductible;
    deductibleFactor = clamp(Math.pow(ratio, -def.deductibleElasticity), 0.7, 1.2);
  }
  factors.push({
    name: 'deductibleCredit',
    value: deductible,
    factor: round4(deductibleFactor),
    description:
      def.deductibleElasticity > 0
        ? `Deductible ${CURRENCY} ${deductible.toLocaleString('en-US')} (reference ${CURRENCY} ${def.referenceDeductible.toLocaleString('en-US')})`
        : 'No deductible applies to this product',
  });

  // 6. Multi-policy discount
  const multiFactor = existingPolicies >= 2 ? 0.88 : existingPolicies === 1 ? 0.93 : 1;
  factors.push({
    name: 'multiPolicyDiscount',
    value: existingPolicies,
    factor: multiFactor,
    description:
      existingPolicies > 0
        ? `${Math.round((1 - multiFactor) * 100)}% bundle discount for ${existingPolicies} other Lakeside polic${existingPolicies === 1 ? 'y' : 'ies'}`
        : 'No other Lakeside policies',
  });

  let annual = def.baseRate * coverageFactor * band.factor * territoryFactor * deductibleFactor * multiFactor;
  if (annual < def.minimumPremium) {
    factors.push({
      name: 'minimumPremium',
      value: def.minimumPremium,
      factor: round4(def.minimumPremium / annual),
      description: `Raised to the minimum annual premium of ${CURRENCY} ${def.minimumPremium}`,
    });
    annual = def.minimumPremium;
  }
  const annualPremium = round2(annual);
  const monthlyPremium = round2((annual / 12) * 1.02);

  // Risk score 0-1: the risk relativity (age × territory, plus a mild coverage-size effect) mapped
  // through r / (1 + r), so the reference risk scores 0.5.
  const relativity = band.factor * territoryFactor * Math.pow(coverage / def.referenceCoverage, 0.1);
  const riskScore = round4(clamp(relativity / (1 + relativity), 0, 1));
  const riskBand = riskScore < 0.45 ? 'low' : riskScore < 0.6 ? 'medium' : 'high';

  return {
    quoteId: `Q-${crypto.randomUUID()}`,
    product,
    insuranceType: def.label,
    monthlyPremium,
    annualPremium,
    currency: CURRENCY,
    riskScore,
    riskBand,
    coverageAmount: coverage,
    deductible,
    age,
    ageBand: band.band,
    territory: territory.code,
    factors,
    createdAt: new Date().toISOString(),
  };
}

module.exports = { rateQuote, resolveProduct, territoryFor, ValidationError, toNumber, PRODUCTS, CURRENCY };
