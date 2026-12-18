// @flow

import * as React from "react"
import { Redirect } from "react-router-dom"
import { Loader } from "semantic-ui-react"

export type Props = {
  user: ?User,
  customer: ?Customer,
  children: (customer: Customer) => React.Node,
}

/**
 * Renders its children only once the logged-in user's customer record is
 * available (same rules as the My Policies page): shows a loader while the
 * user/customer is loading and redirects to the registration form when the
 * profile is incomplete.
 */
export default function CustomerGate({ user, customer, children }: Props) {
  const isLoadingUser = user == null
  const isLoadingCustomer = !!(
    user &&
    user.customerId != null &&
    customer == null
  )
  if (isLoadingUser || isLoadingCustomer) {
    return <Loader active />
  }
  if (user != null && user.customerId == null && customer == null) {
    return <Redirect to={"/complete-registration"} />
  }
  if (customer == null) {
    return null
  }
  return children(customer)
}
