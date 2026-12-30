# Premium collection - Business Observability Design

From the premium invoice issued when a policy is created to the customer's payment. Answers: how much premium is billed
and collected, how many payments fail at the gateway, and how long invoices stay open.

- Slug: `premium-collection`
- dtctl context: the team context for the shared demo tenant, kept out of git (pass it as `--context` on every command)
- Mode: build-new (isolated). Overlap check 2026-12-29: 0 Business Flows, 0 HTTP capture rules, 0 OpenPipeline bizevent
  processors, 0 dashboards matched `lakeside|mutual|quote|policy|claim|payout|premium|invoice`. 5 live bizevent types
  matched: the code-sent `com.lakesidemutual.*` events (providers `lakeside-mutual/<service>`), removed from the code in
  this change.
- Names in use (must not be reused): providers `lakeside-mutual/quote-rating-service`, `lakeside-mutual/claims-service`,
  `lakeside-mutual/billing-service`; event types `com.lakesidemutual.*`
- Sensitive data observed in existing resources: none
- Deployment: one (namespace `lakeside-mutual` on the k3s demo instance); matchers pin the namespace
- Log and span source: the OneAgent copies (`dt.openpipeline.source == "oneagent"`), which reach the default pipelines today.
  OTLP copies are routed by an earlier shared-tenant route and are left alone.
- Event provider: `lakeside-mutual.premium-collection`
- Correlation field (normalized): `invoiceId` (per run: one per invoice)
- Analysis type: `fulfillment` / label "Invoices paid"
- KPI: `paymentAmount` as "Premium collected" (CHF), calculation `sum`, carried by `payment-completed`
- Expected end-to-end duration: hours to days (customers pay open invoices on later visits)
- Priority: high
- Default-pipeline side effect: the matched billing-service log lines go to the new pipeline instead of the default
  logs pipeline. They are still stored in the default logs bucket.
- Owned pipelines extended: none

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source | Captured fields |
|---|------|----------|-----------|------------|--------------------|-----------------|
| 1 | Invoice issued | no | logs `billing-service`: "invoice created" | `lakeside-mutual.premium-collection.invoice-issued` | JSON field `invoice.id` | invoiceId, policyId, customerId, invoiceAmount, currency |
| 2e | Payment failed (isError) | no | logs `billing-service`: "payment failed at the payment gateway" with a non-empty `invoice.id` | `lakeside-mutual.premium-collection.payment-failed` | JSON field `invoice.id` | invoiceId, paymentId, paymentAmount, currency, paymentMethod, error |
| 2 | Payment completed | yes | logs `billing-service`: "payment completed" with a non-empty `invoice.id` (ad-hoc payments without an invoice are not premium collection and are skipped) | `lakeside-mutual.premium-collection.payment-completed` | JSON field `invoice.id` | invoiceId, paymentId, paymentAmount, currency, paymentMethod, customerId |

User events are not used: the portal's payment result is confirmed by the same backend step, and Locust pays invoices
through the API without a browser.

## Review gates

- Sensitive fields: none. No card data is logged or captured (`paymentMethod` is `card`/`ach`/...).
- Estimated volume: about 130 invoices and 210 payments per hour, so about 350 business events per hour.
- Steps that cannot correlate: none.
- Routing shadowing check: none of the 8 existing logs routes matches these OneAgent lines.

## Applied (2026-12-29)

- [x] Phase 5 capture config (logs pipeline + appended logs route)
- [x] Phase 7 Business Flow
- [x] Phase 8 dashboard
- [ ] 2026-12-30: Business Flow set as a Smartscape entity (`isSmartscapeTopologyEnabled: true`, monitoring
  frequency and timeframe 1 hour, many times the flow's end-to-end duration), so Davis can link IT problems on the
  flow's hosts and processes to it. Applied and read back; the `BIZ_FLOW` entity had not appeared two minutes later.
  The docs don't say whether the app's scheduled evaluation or an edit in the Business Flow app creates it.
