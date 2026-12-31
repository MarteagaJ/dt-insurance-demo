# Quote-to-Policy - Business Observability Design

From a customer's quote request in the Customer Self-Service portal, through automated underwriting and rating, to the
customer's decision and the issued policy. Answers: how many quotes convert to policies, how fast, at what premium, and
where they are lost (rejected or expired).

- Slug: `quote-to-policy`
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
- Event provider: `lakeside-mutual.quote-to-policy`
- Correlation field (normalized): `quoteRequestId` (the insurance quote request ID, per run: one per quote)
- Analysis type: `conversion` / label "Policies issued"
- KPI: `monthlyPremium` as "Premium bound" (CHF per month), calculation `sum`, carried by `policy-issued`
- Expected end-to-end duration: about 10 minutes on average in the demo (median 8 minutes, at most 45; see "Realistic
  lifecycle" below). Unanswered quotes expire after 60 minutes.
- Priority: high
- Default-pipeline side effect: the matched log lines (a handful per quote) go to the new pipeline instead of the
  default logs pipeline. They are still stored in the default logs bucket.
- Owned pipelines extended: none

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source | Captured fields |
|---|------|----------|-----------|------------|--------------------|-----------------|
| 1 | Quote requested | no | OneAgent HTTP capture rule ([capture/http-quote-requested.json](capture/http-quote-requested.json)) on `customer-self-service-backend` `POST /insurance-quote-requests`, status 200 | `lakeside-mutual.quote-to-policy.quote-requested` | response body `id` | quoteRequestId, customerId, insuranceType |
| 2 | Quote offered (automated underwriting and rating) | no | logs `policy-management-backend`: "Automatic quote: quote-rating-service rated request N (product) at P CUR per month (quoteId=Q-...)", or the fallback "Automatic quote: quote-rating-service failed for request N (error); using the local premium P CUR" | `lakeside-mutual.quote-to-policy.quote-offered` | parsed | quoteRequestId, quoteId and product (rated only), monthlyPremium, currency, premiumSource (`quote-rating-service` or `local-fallback`) |
| 3 | Quote accepted | no | logs `policy-management-backend`: "The insurance quote for request N has been accepted" | `lakeside-mutual.quote-to-policy.quote-accepted` | parsed | quoteRequestId |
| 3e | Quote rejected by customer (isError) | yes | logs `policy-management-backend`: "The insurance quote for request N has been rejected" | `lakeside-mutual.quote-to-policy.quote-rejected` | parsed | quoteRequestId |
| 3x | Quote expired (isError) | yes | logs `customer-self-service-backend`: "The insurance quote for insurance quote request N has expired.", from `InsuranceQuoteExpiredMessageConsumer` only (matched on the logger name) | `lakeside-mutual.quote-to-policy.quote-expired` | parsed | quoteRequestId |
| 4 | Policy issued | yes | logs `policy-management-backend`: "Policy P issued for insurance quote request N (customer C, premium A CUR per month)" (**new log line**, see below) | `lakeside-mutual.quote-to-policy.policy-issued` | parsed | quoteRequestId, policyId, customerId, monthlyPremium, currency |

Step 4 had no evidence at design time: the policy was created in `CustomerDecisionMessageConsumer` without a log line
that ties the policy ID to the quote request. Commit 710b618 added one `logger.info` line there (no business event is
sent from code).

### Fixed 2026-12-30 (found after the first deployment)

- **Step 1 fired after step 2.** It was captured from "The insurance quote request N has been accepted.", which
  customer-self-service-backend logs when policy-management's quote *response* arrives (0 of 146 request IDs had step 1
  before step 2). Neither backend logs the request ID when a request arrives, so step 1 is now an HTTP capture rule on
  the create call, which reads the new ID from the response body. Scope: the demo's OneAgent host group (one
  deployment serves the endpoint), recorded in the git-ignored `applied.ids.json`. Shadowing check: none of the 65
  environment-scoped rules matches the path; the host group had no rules. The rule stores the JSON number as a
  double, while the log steps parse the ID as a long, so a small bizevents pipeline
  ([capture/pipeline-bizevents.json](capture/pipeline-bizevents.json)) casts it with `toLong()`, reached by a bizevents
  route appended after the three existing ones ([capture/routing-entry-bizevents.json](capture/routing-entry-bizevents.json)).
  Checked live: every request ID's step 1 now precedes step 2 (60 of 60, median 2.2 s apart), and the ID is a long.
  The roughly 20 step 1 events from the first five minutes, before the cast, stay doubles.
- **Issued policies also counted as expired.** Upstream `PolicyCreatedMessageConsumer` logs the same "... has expired."
  text when a policy is created. In 24 hours all 2,408 such lines came from that consumer, none from
  `InsuranceQuoteExpiredMessageConsumer` (quotes then expired after 30 days, so real expiries were rare in a young demo; since 2026-12-31 they expire after
60 minutes). The
  step 3x matchers now also require `matchesPhrase(content, "InsuranceQuoteExpiredMessageConsumer")`, which matches
  the logger name in JSON and plain-text logs. The misleading upstream log text is left unchanged.
- **Fallback premiums had no step 2.** The fallback line is now parsed too, and `premiumSource` tells the two apart.
  It did not occur in the 24 hours checked.

### Realistic lifecycle (2026-12-31)

The flow averaged 1.5 to 2.7 minutes: the load generator accepted 85% of quotes the moment it saw the offer (median 31 s
after it, p90 2 minutes) and gave up after 15 minutes, while quotes stayed valid for 30 days, so walk-aways never showed
as expired. In personal lines, rating is instant and binding issues the policy at once, but customers decide hours to
days after the offer (quotes are valid about 30 days) and many never answer. The demo compresses that:

| Step | Before | Now |
|---|---|---|
| Requested → offered | 1-3 s (automatic rating) | unchanged |
| Offered → decision | median 31 s | log-normal, median 8 minutes, p90 about 20, at most 45 (Locust return visits) |
| Outcomes | 85% accepted, 15% rejected | 65% accepted, 15% declined, 20% never answer and expire |
| Quote validity | 30 days | 60 minutes (`QUOTE_VALIDITY_MINUTES`; the expiry check runs every minute) |
| Accepted → issued | milliseconds | unchanged (online binding) |

Expected average: about 10 minutes, under the 30-minute limit for Business Flow KPI alerts. The flow's monitoring
timeframe goes from 1 to 4 hours (at least 3-4 times the average and longer than the 60-minute expiry) and its bucket
is set explicitly to `default_bizevents`. The dashboard's stuck tile now flags each step against its own expected
wait: not offered after 5 minutes, offered but neither decided nor expired after 65 minutes, accepted but not issued
after 5 minutes. About 15% fewer policies are issued, so somewhat fewer invoices and claims follow.

Also in this change: every log-based step copies the host, process and trace fields (as in Claim-to-Payout), so the
Business Flow can link the flow's entity to its hosts and processes and each event opens its trace. The logs route now
also matches the fallback "quote-rating-service failed for request" line, which the pipeline parsed but the route did
not send to it.

## Review gates

- Sensitive fields: none. `customerId` is a pseudonymous ID; no names, emails or addresses are captured.
- Estimated volume: about 215 quote requests per hour at design time (about 400 per hour at the 2026-12-30 peak),
  so roughly four business events per quote request across all steps.
- Steps that cannot correlate: none (step 4's log line is deployed).
- Routing shadowing check: none of the 8 existing logs routes matches these OneAgent lines (they reach `logs:default`).
- Capture-rule shadowing check (step 1): no enabled rule in the environment or host-group scope matches
  `POST /insurance-quote-requests`.

## Applied (2026-12-29)

- [x] policy-management-backend log line deployed (instance restarted 2026-12-29; `policy-issued` events verified)
- [x] Phase 5 capture config (logs pipeline + appended logs route)
- [x] Phase 7 Business Flow
- [x] Phase 8 dashboard
- [x] 2026-12-30 fixes: step 1 HTTP capture rule created, logs pipeline updated (old step 1 removed, expiry matcher
  narrowed, fallback added); both read back identical to the files. Bizevents cast pipeline created and its route
  appended (position 4 of 4). All 11 dashboard tile queries still run. Events from before the fix (false expiries,
  late step 1) stay in the data and age out of the dashboards' timeframe.
- [x] 2026-12-30: Business Flow set as a Smartscape entity (`isSmartscapeTopologyEnabled: true`, monitoring
  frequency and timeframe 1 hour, many times the flow's end-to-end duration), so Davis can link IT problems on the
  flow's hosts and processes to it. Applied and read back; the `BIZ_FLOW` entity had not appeared two minutes later.
  The docs don't say whether the app's scheduled evaluation or an edit in the Business Flow app creates it.
- [x] 2026-12-31 realistic lifecycle (`be99c01`): logs pipeline, logs route, Business Flow (on top of the live object,
  which the app had saved as version 13 with label "Conversions", kept) and dashboard applied and read back identical;
  services restarted 22:28 UTC. First 30 minutes: 45 quotes, 28 accepted (62%), 8 declined (18%), 9 unanswered (20%,
  expire from 23:29 UTC); median decision 8 minutes after the request (max 31), end-to-end average 9 minutes, no step
  out of order. Every new event carries host, process and trace fields. Not yet seen: the first expiries, and the
  `BIZ_FLOW` entity (needs a save in the Business Flow app).
- [x] 2026-12-31 23:13 UTC: `BIZ_FLOW` entity created when the user saved the flow in the Business Flow app (after adding
  `business-analytics:business-flows:write`). Re-applying the flow through the API first, unchanged and with
  `isSmartscapeTopologyEnabled` toggled off and on, created none. The save kept every setting (4 h timeframe, 1 h
  frequency, `default_bizevents`); minutes later the entity already had `uses` edges to the demo host and the flow's
  processes, because the events carried the host and process fields by then.
