# Premium collection - Business Observability Design

From the premium invoice issued when a policy is created to its payment, by autopay or by the customer, with reminders and
cover suspension for invoices that stay unpaid. Answers: how much premium is billed and collected, how many payments fail
at the gateway, how many invoices go overdue or lose cover, and how long invoices stay open.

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
- Expected end-to-end duration: about 15 minutes on average in the demo (invoices are due 15 minutes after issue, standing
  for 30 days; see "Realistic lifecycle" below). Unpaid invoices lose cover 30 minutes after issue.
- Priority: high
- Default-pipeline side effect: the matched billing-service log lines go to the new pipeline instead of the default
  logs pipeline. They are still stored in the default logs bucket.
- Owned pipelines extended: none

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source | Captured fields |
|---|------|----------|-----------|------------|--------------------|-----------------|
| 1 | Invoice issued | no | logs `billing-service`: "invoice created" | `lakeside-mutual.premium-collection.invoice-issued` | JSON field `invoice.id` | invoiceId, policyId, customerId, invoiceAmount, currency, collectionMethod, dueAt |
| 1r | Payment reminder (dashboard only, not a flow step) | no | logs `billing-service`: "payment reminder sent" (manual invoice unpaid at its due date, or autopay failed in every attempt) | `lakeside-mutual.premium-collection.payment-reminder` | JSON field `invoice.id` | invoiceId, policyId, customerId, invoiceAmount, currency, collectionMethod, dueAt, reminderReason |
| 2e | Payment failed (isError) | no | logs `billing-service`: "payment failed at the payment gateway" with a non-empty `invoice.id` (a customer's attempt or an autopay attempt; both can be retried) | `lakeside-mutual.premium-collection.payment-failed` | JSON field `invoice.id` | invoiceId, paymentId, paymentAmount, currency, paymentMethod, paymentChannel, collectionMethod, collectionAttempt, error |
| 2 | Payment completed | yes | logs `billing-service`: "payment completed" with a non-empty `invoice.id` (ad-hoc payments without an invoice are not premium collection and are skipped) | `lakeside-mutual.premium-collection.payment-completed` | JSON field `invoice.id` | invoiceId, paymentId, paymentAmount, currency, paymentMethod, customerId, paymentChannel (`customer`, `autopay`), collectionMethod, collectionAttempt |
| 2s | Cover suspended (isError) | yes | logs `billing-service`: "cover suspended for an unpaid invoice" (grace period over) | `lakeside-mutual.premium-collection.cover-suspended` | JSON field `invoice.id` | invoiceId, policyId, customerId, invoiceAmount, currency, collectionMethod, dueAt, collectionAttempts |

Every step also copies the host, process and trace fields (`dt.entity.*`, `dt.smartscape.*`, `k8s.*`, `host.name`,
`trace_id`/`trace.id`, `span_id`/`span.id`, `trace_sampled`), so the Business Flow entity gets edges to the flow's hosts
and processes and each event opens its trace (autopay payments open their collection run).

User events are not used: the portal's payment result is confirmed by the same backend step, and Locust pays invoices
through the API without a browser.

## Realistic lifecycle (2026-12-31)

The flow averaged 1 to 2 minutes (invoice to payment median about 1 minute, p90 20 minutes): invoices had no due date,
and any load-generator customer who saw an open invoice paid it at once. In practice an insurer sends the premium
invoice 2-4 weeks before it is due; most customers pay by direct debit or a card on file, charged on the due date, and
the rest pay around the due date. Late payers get a reminder, and under Swiss law (VVG Art. 20) cover is suspended if
the reminder's 14-day deadline passes. The demo compresses that (1 minute stands for about 2 days):

| | Before | Now |
|---|---|---|
| Due date | none | 15 minutes after issue (`INVOICE_DUE_SECONDS`) |
| Autopay (60%, `AUTOPAY_SHARE`) | none | charged by billing-service in the first collection run at or after the due date (runs every 5 minutes on the clock), up to 3 attempts |
| Manual (40%) | paid within about a minute | paid on a later customer visit: log-normal, median 8 minutes after acceptance, at most 28; about 15% after the due date; 5% never |
| Overdue | none | reminder at the due date (`payment-reminder`) |
| Unpaid | stays open | cover suspended 15 minutes after the due date (`cover-suspended`, isError) |

Expected average: about 15 minutes (autopay about 17, manual about 10), under the 30-minute limit for Business Flow KPI
alerts. The reminder is not a flow step, because most invoices skip it (like the adjuster referral in Claim-to-Payout);
the dashboard's funnel, stuck, reasons and cycle-time tiles show it. The flow's monitoring timeframe goes from 1 to 4
hours and its bucket is set explicitly to `default_bizevents`. Invoices created before the change have no due date and
are left out of collection, reminders and suspension.

## Review gates

- Sensitive fields: none. No card data is logged or captured (`paymentMethod` is `card`/`ach`/...).
- Estimated volume: about 130 invoices and 210 payments per hour, so about 350 business events per hour.
- Steps that cannot correlate: none.
- Routing shadowing check: none of the 8 existing logs routes matches these OneAgent lines.

## Applied (2026-12-29)

- [x] Phase 5 capture config (logs pipeline + appended logs route)
- [x] Phase 7 Business Flow
- [x] Phase 8 dashboard
- [x] 2026-12-30: Business Flow set as a Smartscape entity (`isSmartscapeTopologyEnabled: true`, monitoring
  frequency and timeframe 1 hour, many times the flow's end-to-end duration), so Davis can link IT problems on the
  flow's hosts and processes to it. Applied and read back; the `BIZ_FLOW` entity had not appeared two minutes later.
  The docs don't say whether the app's scheduled evaluation or an edit in the Business Flow app creates it.
- [x] 2026-12-31 realistic lifecycle (`be99c01`): logs pipeline (reminder and cover-suspended events, host, process
  and trace fields), logs route, Business Flow (on top of the live object, version 13, label "Unique flows
  fulfilled" kept) and dashboard applied and read back identical; billing-service restarted 22:27 UTC (Postgres
  columns added). First 30 minutes: autopay invoices paid in collection runs 16-19 minutes after issue (6 of 6),
  manual invoices paid by customers after 2-20 minutes (8), one after its reminder at 15 minutes; no payment failures,
  no step out of order. Autopay payment events open their own `billing.autopay_charge` span (6 of 6). Not yet seen:
  a cover suspension (needs a customer who never pays, 30 minutes after issue), and the `BIZ_FLOW` entity.
- [x] 2026-12-31 23:12 UTC: `BIZ_FLOW` entity created when the user saved the flow in the Business Flow app (after adding
  `business-analytics:business-flows:write`). Re-applying the flow through the API first, unchanged and with
  `isSmartscapeTopologyEnabled` toggled off and on, created none. The save kept every setting (4 h timeframe, 1 h
  frequency, `default_bizevents`); minutes later the entity already had `uses` edges to the demo host and the flow's
  processes, because the events carried the host and process fields by then.
