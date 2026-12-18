// @flow
/**
 * Client-side part of the `frontend.jsErrors` problem pattern
 * (docs/ARCHITECTURE.md §5.3). The flag is polled from the feature-flag
 * service every REACT_APP_FLAG_POLL_INTERVAL_SECONDS (default 15). The poller
 * fails open: when the flag service is unreachable the flag counts as
 * disabled. When enabled, `maybeThrowFrontendError()` throws an uncaught
 * JavaScript error for `params.percent` % of the interactions, so Dynatrace
 * RUM records JavaScript errors on the Quote and Claims pages.
 */
import { getFlag } from "./api/newservices"
import { flagPollIntervalSeconds } from "./config"

const FLAG_KEY = "frontend.jsErrors"

let state = { enabled: false, percent: 50 }
let timer: ?IntervalID = null

async function poll() {
  try {
    const flag = await getFlag(FLAG_KEY)
    const percent = Number(flag && flag.params && flag.params.percent)
    const next = {
      enabled: !!(flag && flag.enabled),
      percent: isNaN(percent) ? 50 : Math.max(0, Math.min(100, percent)),
    }
    if (next.enabled !== state.enabled || next.percent !== state.percent) {
      // eslint-disable-next-line no-console
      console.info(
        `feature flag ${FLAG_KEY} changed: enabled=${String(
          next.enabled
        )} params=${JSON.stringify({ percent: next.percent })}`
      )
    }
    state = next
  } catch (_) {
    // fail open
    state = { ...state, enabled: false }
  }
}

export function startFeatureFlagPolling() {
  if (timer != null) {
    return
  }
  poll()
  timer = setInterval(poll, flagPollIntervalSeconds * 1000)
}

export function isFrontendJsErrorsEnabled(): boolean {
  return state.enabled
}

type ErrorFactory = (context: { [string]: any }) => Error

function named(name: string, message: string): Error {
  const error = new Error(message)
  error.name = name
  return error
}

const factories: { [string]: Array<ErrorFactory> } = {
  quote: [
    (ctx) =>
      named(
        "QuoteCalculationError",
        `Premium factor table has no entry for postal code ${
          ctx.postalCode || "unknown"
        } (product=${ctx.product || "auto"})`
      ),
    (ctx) =>
      named(
        "RatingWidgetRenderError",
        `Cannot render premium breakdown: factors[${Math.floor(
          Math.random() * 6
        )}].weight is NaN`
      ),
    () => {
      // A genuine TypeError, as a careless null check would produce it.
      const quote: any = null
      try {
        return new Error(quote.monthlyPremium.toFixed(2))
      } catch (e) {
        return e
      }
    },
    (ctx) =>
      named(
        "RangeError",
        `Coverage ${ctx.coverage || 0} is outside the supported slider range`
      ),
  ],
  claims: [
    (ctx) =>
      named(
        "ClaimFormValidationError",
        `incidentDate ${ctx.incidentDate || ""} failed validation rule FNOL-17 for claimType=${
          ctx.claimType || "auto"
        }`
      ),
    (ctx) =>
      named(
        "ClaimAttachmentUploadError",
        "Upload of damage photos aborted: chunk 3/7 rejected (413)"
      ),
    () => {
      const selectedPolicy: any = undefined
      try {
        return new Error(selectedPolicy.policyId)
      } catch (e) {
        return e
      }
    },
    (ctx) =>
      named(
        "ClaimStatusPollingError",
        `Unexpected claim status payload for claim ${
          ctx.claimId || "pending"
        }: missing field 'decision'`
      ),
  ],
}

/**
 * Call on user interactions of the Quote ("quote") and Claims ("claims")
 * pages. Throws asynchronously, so the error is uncaught (window.onerror /
 * Dynatrace RUM) but does not break the React tree.
 */
export function maybeThrowFrontendError(
  page: "quote" | "claims",
  context: { [string]: any } = {}
) {
  if (!state.enabled || Math.random() * 100 >= state.percent) {
    return
  }
  const list = factories[page] || factories.quote
  const error = list[Math.floor(Math.random() * list.length)](context)
  setTimeout(() => {
    throw error
  }, 0)
}
