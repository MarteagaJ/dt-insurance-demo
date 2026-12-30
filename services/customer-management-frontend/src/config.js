import env from "@beam-australia/react-env"
import { resolveFrontendUrl } from "./urls"

// Base URLs may be relative (e.g. "/api/customer-management" behind the
// web-gateway) or absolute (e.g. "http://localhost:8100" for local dev).

export const customerSelfServiceBackend =
  env("CUSTOMER_SELF_SERVICE_BACKEND") || ""

export const customerManagementBackend =
  env("CUSTOMER_MANAGEMENT_BACKEND") || ""

// URL of the underwriter console (policy-management-frontend). A value like
// ":8002" (the default) means the web-gateway's underwriter port, or
// underwriting.<domain> when this page is on a host-routed name such as
// agents.<domain> (see resolveFrontendUrl). Set a full URL (e.g.
// https://underwriters.example.com) when the frontends use other hostnames.
export const policyManagementFrontend = resolveFrontendUrl(
  env("POLICY_MANAGEMENT_FRONTEND"),
  "8002",
  "underwriting"
)
