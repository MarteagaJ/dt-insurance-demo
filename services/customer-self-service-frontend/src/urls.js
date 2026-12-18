// @flow
/**
 * Helpers that let the app work with relative API base URLs
 * (e.g. "/api/self-service" behind the web-gateway) as well as with
 * absolute ones (e.g. "http://localhost:8080" for local development).
 *
 * @module urls
 */

function pageHref(): string {
  return typeof window !== "undefined" && window.location
    ? window.location.href
    : "http://localhost/"
}

/**
 * Resolves a (possibly relative) base URL plus an optional path against the
 * current page and returns an absolute http(s) URL. SockJS needs this, because
 * it rejects relative URLs; it derives the ws(s):// URL itself.
 */
export function absoluteUrl(base: string, path: string = ""): string {
  const joined = `${(base || "").replace(/\/+$/, "")}${path}`
  return new URL(joined || "/", pageHref()).href
}

/**
 * Rebases a hypermedia link returned by a backend (for example
 * `http://backend:8080/customers/123/address`) onto the configured base URL.
 * Behind the gateway the backend does not know the `/api/...` prefix that was
 * stripped, so the link would point to the wrong place. The path and query of
 * the link are kept and the base's origin and path prefix are put in front of
 * them (unless the link already contains the prefix).
 */
export function rebaseLink(href: string, base: string): string {
  if (!href) {
    return href
  }
  const baseUrl = new URL((base || "").replace(/\/+$/, "") || "/", pageHref())
  const link = new URL(href, baseUrl.href)
  const basePath = baseUrl.pathname.replace(/\/+$/, "")
  let path = link.pathname
  if (basePath && path !== basePath && !path.startsWith(`${basePath}/`)) {
    path = `${basePath}${path}`
  }
  return `${baseUrl.origin}${path}${link.search}${link.hash}`
}

/**
 * Resolves the URL of another frontend. A value starting with ":" (for
 * example ":8002") means "same host as this page, on that port", which is
 * how the web-gateway exposes the three frontends. Anything else is used as
 * is (without a trailing slash).
 */
export function resolveFrontendUrl(value: ?string, fallbackPort: string): string {
  const v = (value || "").trim() || `:${fallbackPort}`
  if (v.startsWith(":")) {
    const loc = typeof window !== "undefined" ? window.location : null
    const protocol = loc ? loc.protocol : "http:"
    const hostname = loc ? loc.hostname : "localhost"
    return `${protocol}//${hostname}${v}`
  }
  return v.replace(/\/+$/, "")
}
