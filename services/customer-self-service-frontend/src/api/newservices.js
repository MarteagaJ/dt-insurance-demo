/**
 * This module exports functions to call the new Lakeside Mutual services
 * through the web-gateway: quote-rating-service, claims-service,
 * billing-service and feature-flag-service. The gateway passes these paths
 * through unchanged.
 *
 * @module api/newservices
 * @flow
 */
import { apiBase } from "../config"
import { checkStatus } from "./helpers"

function url(path: string): string {
  return `${apiBase}${path}`
}

async function getJson<U>(path: string): Promise<U> {
  const response = await fetch(url(path), {
    method: "GET",
    headers: { Accept: "application/json" },
  })
  return checkStatus(response)
}

async function postJson<T, U>(path: string, body: T): Promise<U> {
  const response = await fetch(url(path), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(body),
  })
  return checkStatus(response)
}

function query(params: { [string]: any }): string {
  return Object.keys(params)
    .filter((key) => params[key] != null && params[key] !== "")
    .map((key) => `${encodeURIComponent(key)}=${encodeURIComponent(params[key])}`)
    .join("&")
}

/** Accepts either a bare array or an object wrapping the array. */
function asList(data: any, ...keys: Array<string>): Array<any> {
  if (Array.isArray(data)) {
    return data
  }
  if (data != null) {
    for (const key of keys) {
      if (Array.isArray(data[key])) {
        return data[key]
      }
    }
  }
  return []
}

/** GET /api/quotes/estimate?product&age&postalCode&coverage */
export function getQuoteEstimate(params: {
  product: string,
  age: number | string,
  postalCode: string,
  coverage?: number | string,
}): Promise<any> {
  return getJson(`/api/quotes/estimate?${query(params)}`)
}

/** GET /api/claims?customerId= */
export async function getClaims(customerId: string): Promise<Array<any>> {
  const data = await getJson(`/api/claims?${query({ customerId })}`)
  return asList(data, "claims", "items", "data")
}

/** POST /api/claims */
export function fileClaim(claim: {
  customerId: string,
  policyId: string,
  claimType: string,
  amount: number,
  description: string,
  incidentDate: string,
}): Promise<any> {
  return postJson("/api/claims", claim)
}

/** GET /api/invoices?customerId= */
export async function getInvoices(customerId: string): Promise<Array<any>> {
  const data = await getJson(`/api/invoices?${query({ customerId })}`)
  return asList(data, "invoices", "items", "data")
}

/** POST /api/payments */
export function payInvoice(payment: {
  invoiceId: string,
  customerId: string,
  amount: number,
  method: "card" | "ach",
}): Promise<any> {
  return postJson("/api/payments", payment)
}

/** GET /api/flags/{key} (404 when the flag does not exist) */
export function getFlag(key: string): Promise<any> {
  return getJson(`/api/flags/${encodeURIComponent(key)}`)
}
