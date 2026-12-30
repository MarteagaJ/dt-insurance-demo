# Claim-to-Payout - Business Observability Design

From a claim submitted in the portal, through the automated fraud assessment and decision, to the payout. Answers: how
many claims are approved, referred or rejected, how long until the customer is paid, and how much is paid out.

- Slug: `claim-to-payout`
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
- Event provider: `lakeside-mutual.claim-to-payout`
- Correlation field (normalized): `claimId` (per run: one per claim)
- Analysis type: `fulfillment` / label "Claims paid"
- KPI: `payoutAmount` as "Claims paid" (CHF), calculation `sum`, carried by `payout-completed`
- Expected end-to-end duration: under 1 minute (decision and payout are synchronous in the demo)
- Priority: high
- Default-pipeline side effect: the matched claims-service and billing-service log lines and one span per claim go to the
  new pipelines instead of the default pipelines. They are still stored in the default buckets.
- Owned pipelines extended: none

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source | Captured fields |
|---|------|----------|-----------|------------|--------------------|-----------------|
| 1 | Claim submitted | no | spans `claims-service`: span `claims.process` (OneAgent copy) | `lakeside-mutual.claim-to-payout.claim-submitted` | span attribute `claim.id` | claimId, claimType, claimAmount, policyId, customerId |
| 2 | Claim approved | no | logs `claims-service`: "claim ... decided", `claim.status == "approved"` | `lakeside-mutual.claim-to-payout.claim-approved` | JSON field `claim.id` | claimId, claimType, claimAmount, fraudScore, decisionReason, processingMs |
| 2r | Claim referred for review | no | same line, `claim.status == "review"` | `lakeside-mutual.claim-to-payout.claim-referred` | JSON field `claim.id` | same |
| 2e | Claim rejected (isError) | yes | same line, `claim.status == "rejected"` | `lakeside-mutual.claim-to-payout.claim-rejected` | JSON field `claim.id` | same |
| 3 | Payout completed | yes | logs `billing-service`: "payout completed" | `lakeside-mutual.claim-to-payout.payout-completed` | JSON field `claim.id` | claimId, payoutId, payoutAmount, currency, customerId |
| 3e | Payout failed (isError) | no | logs `billing-service`: "payout failed at the payment gateway" | `lakeside-mutual.claim-to-payout.payout-failed` | JSON field `claim.id` | claimId, payoutId, payoutAmount, currency, error |

Claim submission comes from spans to use the attributes claims-service already puts on its processing span; every other
step comes from the JSON log lines. User events are not used: every step is a backend action, and part of the demo
traffic (Locust) calls the API without a browser, so a browser step would undercount.

## Review gates

- Sensitive fields: none. `customerId` and `policyId` are pseudonymous IDs.
- Estimated volume: about 310 claims per hour, so about 950 business events per hour.
- Steps that cannot correlate: none.
- Routing shadowing check: the shared-tenant "OTel spans" route claims only OTLP spans; OneAgent `claims.process`
  spans and the OneAgent log lines reach the default pipelines today.

## Applied (2026-12-29)

- [x] Phase 5 capture config (spans pipeline + route, logs pipeline + route)
- [x] Phase 7 Business Flow
- [x] Phase 8 dashboard
- [ ] 2026-12-30: Business Flow set as a Smartscape entity (`isSmartscapeTopologyEnabled: true`, monitoring
  frequency and timeframe 1 hour, many times the flow's end-to-end duration), so Davis can link IT problems on the
  flow's hosts and processes to it. Applied and read back; the `BIZ_FLOW` entity had not appeared two minutes later.
  The docs don't say whether the app's scheduled evaluation or an edit in the Business Flow app creates it.
