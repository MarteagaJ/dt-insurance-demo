import {
  customerSelfServiceBackend,
  policyManagementBackend,
  customerManagementBackend,
} from "./config"
import { ApiError } from "./api/helpers"

const errorMessages = {
  invalidLoginCredentials: "Invalid email address or password",
  customerSelfServiceBackendNotAvailable: `The Customer Self-Service backend ${customerSelfServiceBackend} is currently not available. Please follow the instructions in the corresponding README to ensure that it is running and listening on the right port.`,
  policyManagementBackendNotAvailable: `The Policy Management backend ${policyManagementBackend} is currently not available.  Please follow the instructions in the corresponding README to ensure that it is running and listening on the right port.`,
  customerManagementBackendNotAvailable: `The Customer Management backend ${customerManagementBackend} is currently not available. Please follow the instructions in the corresponding README to ensure that it is running and listening on the right port.`,
  emailAddressAlreadyRegistered: "This email address is already registered.",
  noPolicyAvailable: "No policy available.",
}

/**
 * Turns an error from one of the new services into a friendly message.
 * @param {*} error the thrown error (ApiError or a network error)
 * @param {string} what what the user tried to do, e.g. "file your claim"
 */
export function describeServiceError(error, what) {
  if (error instanceof ApiError) {
    const body = error.body || {}
    const detail =
      (typeof body === "string" && body) ||
      (typeof body.detail === "string" && body.detail) ||
      body.message ||
      body.error ||
      ""
    if (error.code >= 500) {
      return `Sorry, we could not ${what} right now. Our systems are having a problem (HTTP ${error.code}). Please try again in a moment.`
    }
    if (error.code === 404) {
      return `Sorry, we could not ${what}: the requested item was not found.`
    }
    return `We could not ${what}: ${
      detail || error.statusText || `HTTP ${error.code}`
    }`
  }
  return `Sorry, we could not ${what}. The service is currently not reachable. Please check your connection and try again.`
}

export default errorMessages
