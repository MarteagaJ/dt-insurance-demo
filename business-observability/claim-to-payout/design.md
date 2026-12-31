# Claim-to-Payout - Business Observability Design

From a claim submitted in the portal, through the automated fraud assessment, an adjuster review for high-value or
suspicious claims, and the decision, to the payout in the next payment run. Answers: how many claims are approved,
referred or rejected, how long until the customer is paid (straight-through vs adjuster review), and how much is paid
out.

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
- Expected end-to-end duration (since 2026-12-31): about 8 minutes straight-through (decision in the request, payout in
  the next 15-minute payment run), about an hour with an adjuster review (20 to 90 minutes). The average stays under 30
  minutes, the limit for Business Flow KPI anomaly alerts. Before 2026-12-31 the whole claim ran in one request (about
  0.2 s).
- Priority: high
- Default-pipeline side effect: the matched claims-service and billing-service log lines go to the new logs pipeline
  instead of the default pipeline. They are still stored in the default buckets. (Until 2026-12-31 one span per claim,
  `claims.process`, also went to a Claim-to-Payout spans pipeline; that pipeline and its route are deleted, and the spans
  go through the default pipeline again.)
- Owned pipelines extended: none

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source | Captured fields |
|---|------|----------|-----------|------------|--------------------|-----------------|
| 1 | Claim submitted | no | logs `claims-service`: "claim ... received" (written on arrival) | `lakeside-mutual.claim-to-payout.claim-submitted` | JSON field `claim.id` | claimId, claimType, claimAmount, policyId, customerId |
| - | Referred to an adjuster (not a flow step) | no | logs `claims-service`: "claim ... referred to an adjuster", `claim.status == "review"` | `lakeside-mutual.claim-to-payout.claim-referred` | JSON field `claim.id` | claimId, claimType, claimAmount, fraudScore, decisionReason, decidedBy, reviewKind, processingMs |
| 2 | Claim approved | no | logs `claims-service`: "claim ... decided", `claim.status == "approved"` (by the request or the adjuster) | `lakeside-mutual.claim-to-payout.claim-approved` | JSON field `claim.id` | same as referred |
| 2e | Claim rejected (isError) | yes | same line, `claim.status == "rejected"` | `lakeside-mutual.claim-to-payout.claim-rejected` | JSON field `claim.id` | same as referred |
| 3 | Payout completed | yes | logs `billing-service`: "payout completed" | `lakeside-mutual.claim-to-payout.payout-completed` | JSON field `claim.id` | claimId, payoutId, payoutAmount, currency, customerId |
| 3e | Payout failed (isError) | no | logs `claims-service`: "claim ... payout failed N times, left pending" (after the last retry) | `lakeside-mutual.claim-to-payout.payout-failed` | JSON field `claim.id` | claimId, payoutId, payoutAmount, currency, customerId, error, payoutAttempts |

Every step comes from a JSON log line written when the step happens, so the steps are in order in time. Every event also
carries the trace of its step (`trace_id`, `span_id`, `trace.id`, `span.id`, `trace_sampled`, copied from the OneAgent
log record since 2026-12-31) and its host and process context (`dt.entity.*`, `dt.smartscape.*`, `host.name`,
`k8s.*`), so the event opens the exact trace and the flow's entity links to the hosts and processes. Request steps
point at claims-service's `POST /api/claims` span, adjuster decisions at `claims.adjuster_review`, and payouts at
billing-service's span inside the `claims.payment_run` trace. The referral is
captured but is not a flow step: a referred claim stays in flight between "Claim submitted" and "Claim decision" until
the adjuster decides, so the first transition's duration includes the review. The dashboard's cycle-time tile splits
straight-through and adjuster-review claims. User events are not used: every step is a backend action, and part of the
demo traffic (Locust) calls the API without a browser, so a browser step would undercount.

### Fixed 2026-12-31: negative durations

The flow showed negative average durations (about -0.2 ms and -12 ms). In 263 of 263 claims checked the payout was
recorded before the decision and before the submission, for two reasons:

- Step 1 came from the `claims.process` span, and a span-extracted business event carries the span's end time, about
  220 ms after the claim arrived and after everything inside the span.
- claims-service called billing-service for the payout before it wrote the "decided" line.

Step 1 now comes from the "received" line, the decision line is written before any payout, and the payout runs later in
a payment run. The spans pipeline and its route were deleted the same day (backups in `backup/`, git-ignored). Billing still logs every failed gateway attempt; the
payout-failed step now comes from claims-service after the last retry, so a payout that succeeds on retry isn't counted
as a failure. Events captured before the fix keep their old timestamps, so views that include them still show them.

## Review gates

- Sensitive fields: none. `customerId` and `policyId` are pseudonymous IDs.
- Estimated volume: about 310 claims per hour, so about 950 business events per hour (plus about 30 referrals).
- Step order in time: checked with verification Step 3b after each change.
- Steps that cannot correlate: none.
- Routing shadowing check: the shared-tenant "OTel spans" route claims only OTLP spans; OneAgent `claims.process`
  spans and the OneAgent log lines reach the default pipelines today.

## Applied (2026-12-29)

- [x] Phase 5 capture config (spans pipeline + route, logs pipeline + route; the spans pipeline and route were deleted on
  2026-12-31)
- [x] Phase 7 Business Flow
- [x] Phase 8 dashboard
- [ ] 2026-12-31: realistic lifecycle and step order (claims-service adjuster review and payment runs; step 1 from the
  "received" line; referral out of the flow; payout-failed from claims-service; span processor disabled; flow monitoring
  timeframe 3 hours; dashboard funnel, cycle time by path, stuck thresholds per step)
- [x] 2026-12-31: Business Flow is a Smartscape entity (`BIZ_FLOW`, created 21:10 UTC), so Davis can link IT problems on
  the flow's hosts and processes to it. Settings, checked against the docs ("evaluation timeframe at least three to four
  times the average duration"): priority `high`; monitoring frequency 1 hour; monitoring timeframe 4 hours (the app's
  choices are 1, 2, 4, 6 and 12 hours, 1 and 3 days, 1, 2, 4 and 8 weeks; the average claim takes about 5 to 12
  minutes and the slowest normal claim, a 90-minute review plus payment-run waits and two payout retries, about 2.25
  hours); `bizeventBuckets: ["default_bizevents"]`, where all the flow's events land. Writing
  `isSmartscapeTopologyEnabled` through the Settings API (2026-12-30) did not create the entity, and a value outside
  the app's choices (3 hours) showed as "Select an option". The entity appeared when a user with
  `business-analytics:business-flows:write` picked 4 hours and saved the flow in the Business Flow app. That save also
  set `analysisCustomLabel` to "Unique flows fulfilled" and dropped `isRoot`; business-flow.json now matches.
  The entity had no edges at first: the log-based processors copied only business fields, so the events had no host
  or process context. Since 21:17 UTC every processor also copies 17 topology fields from its log line
  (`dt.entity.*`, `dt.smartscape.*`, `host.name`, `k8s.*`); the entity still had no edges two hours later, and got
  them (`uses` edges to the demo host and 3 processes) only when the user saved the flow again in the Business Flow
  app (2026-12-31, about 23:30 UTC). After the topology fields change, save the flow in the app again.
  **Re-apply this flow on top of the live object**, never the file alone: the live `smartscapeEntityId` (kept out of
  git) must be preserved, or the flow loses its entity.