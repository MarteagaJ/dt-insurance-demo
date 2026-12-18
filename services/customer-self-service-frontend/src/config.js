import env from "@beam-australia/react-env"

// All base URLs may be relative (e.g. "/api/self-service" behind the
// web-gateway) or absolute (e.g. "http://localhost:8080" for local dev).

export const customerSelfServiceBackend =
  env("CUSTOMER_SELF_SERVICE_BACKEND") || ""

export const policyManagementBackend = env("POLICY_MANAGEMENT_BACKEND") || ""

export const customerManagementBackend =
  env("CUSTOMER_MANAGEMENT_BACKEND") || ""

// Base URL in front of the gateway paths of the new services
// (/api/quotes, /api/claims, /api/invoices, /api/payments, /api/flags).
// Empty means "same origin as the portal", which is the gateway.
export const apiBase = (env("API_BASE") || "").replace(/\/+$/, "")

export const flagPollIntervalSeconds =
  parseInt(env("FLAG_POLL_INTERVAL_SECONDS") || "15", 10) || 15
