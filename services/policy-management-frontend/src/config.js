import { resolveFrontendUrl } from './urls'

// Runtime configuration: window.__ENV is written by the container entrypoint
// (or by `react-env --prefix VUE_APP` in local development); process.env holds
// the build-time defaults from .env.
function env(key) {
  const name = `VUE_APP_${key}`
  if (window.__ENV && window.__ENV[name] !== undefined) {
    return window.__ENV[name]
  }
  return process.env[name]
}

// May be relative ("/api/policy" behind the web-gateway) or absolute
// ("http://localhost:8090" for local development).
export const policyManagementBackend = (
  env('POLICY_MANAGEMENT_BACKEND') || ''
).replace(/\/+$/, '')

// URL of the call-center console (customer-management-frontend). ":8001"
// (the default) means the web-gateway's agent port, or agents.<domain> when
// this page is on a host-routed name such as underwriting.<domain> (see
// resolveFrontendUrl). Set a full URL when the frontends use other hostnames.
export const customerManagementFrontend = resolveFrontendUrl(
  env('CUSTOMER_MANAGEMENT_FRONTEND'),
  '8001',
  'agents'
)
