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
- Expected end-to-end duration: under 5 minutes in the demo (customer decision follows the offer within seconds to minutes;
  unanswered quotes expire)
- Priority: high
- Default-pipeline side effect: the matched log lines (a handful per quote) go to the new pipeline instead of the
  default logs pipeline. They are still stored in the default logs bucket.
- Owned pipelines extended: none

## Steps

| # | Step | Terminal | Mechanism | event.type | Correlation source | Captured fields |
|---|------|----------|-----------|------------|--------------------|-----------------|
| 1 | Quote requested | no | logs `customer-self-service-backend`: "The insurance quote request N has been accepted." | `lakeside-mutual.quote-to-policy.quote-requested` | request ID parsed from the message | quoteRequestId |
| 2 | Quote offered (automated underwriting and rating) | no | logs `policy-management-backend`: "Automatic quote: quote-rating-service rated request N (product) at P CUR per month (quoteId=Q-...)" | `lakeside-mutual.quote-to-policy.quote-offered` | parsed | quoteRequestId, quoteId, product, monthlyPremium, currency |
| 3 | Quote accepted | no | logs `policy-management-backend`: "The insurance quote for request N has been accepted" | `lakeside-mutual.quote-to-policy.quote-accepted` | parsed | quoteRequestId |
| 3e | Quote rejected by customer (isError) | yes | logs `policy-management-backend`: "The insurance quote for request N has been rejected" | `lakeside-mutual.quote-to-policy.quote-rejected` | parsed | quoteRequestId |
| 3x | Quote expired (isError) | yes | logs `customer-self-service-backend`: "The insurance quote for insurance quote request N has expired." | `lakeside-mutual.quote-to-policy.quote-expired` | parsed | quoteRequestId |
| 4 | Policy issued | yes | logs `policy-management-backend`: "Policy P issued for insurance quote request N (customer C, premium A CUR per month)" (**new log line**, see below) | `lakeside-mutual.quote-to-policy.policy-issued` | parsed | quoteRequestId, policyId, customerId, monthlyPremium, currency |

Step 4 had no evidence at design time: the policy was created in `CustomerDecisionMessageConsumer` without a log line
that ties the policy ID to the quote request. Commit 710b618 added one `logger.info` line there (no business event is
sent from code).

### Known issues (found 2026-12-29, after deployment)

- **Step 1 fires after step 2.** "The insurance quote request N has been accepted." is logged when policy-management's
  quote *response* reaches customer-self-service-backend, not when the customer submits the request. In live data
  `quote-requested` never preceded `quote-offered` (0 of 146 request IDs in one hour), and requests that are never
  answered have no step 1. Neither backend logs the request ID on arrival, so a true "requested" step needs a new log
  line (or a capture rule on `POST /insurance-quote-requests`).
- **Issued policies also count as expired.** Upstream `PolicyCreatedMessageConsumer` logs "The insurance quote for
  insurance quote request N has expired." when a policy is created, so the step 3x matcher also fires for issued
  policies (23 of 24 issued requests in a two-hour sample). The matcher needs to exclude that logger, or the message
  needs correcting.
- **Fallback premiums have no step 2.** When quote-rating-service fails, the backend logs "Automatic quote:
  quote-rating-service failed for request N ... using the local premium ..." instead, which the step 2 matcher does not
  catch.

## Review gates

- Sensitive fields: none. `customerId` is a pseudonymous ID; no names, emails or addresses are captured.
- Estimated volume: about 215 quote requests per hour, so about 800 business events per hour across all steps.
- Steps that cannot correlate: none (step 4's log line is deployed).
- Routing shadowing check: none of the 8 existing logs routes matches these OneAgent lines (they reach `logs:default`).

## Applied (2026-12-29)

- [x] policy-management-backend log line deployed (instance restarted 2026-12-29; `policy-issued` events verified)
- [x] Phase 5 capture config (logs pipeline + appended logs route)
- [x] Phase 7 Business Flow
- [x] Phase 8 dashboard
