// @flow

import React, { Fragment } from "react"
import { Menu, Segment } from "semantic-ui-react"
import {
  Link,
  withRouter,
  type Location,
  type RouterHistory,
} from "react-router-dom"

export type Props = {
  actions: {
    logout: () => Promise<void>,
  },
  isAuthenticated: boolean,
  history: RouterHistory,
  location: Location,
  customer: ?Customer,
  user: ?User,
}

// Menu.Item passes unknown props (like data-testid) through to the rendered
// <a> element, so the browser load generator can click the entries.
const MenuBar = (props: Props) => {
  const path = props.location.pathname
  const hasCustomer =
    props.user != null &&
    props.user.customerId != null &&
    props.customer != null

  if (!props.isAuthenticated) {
    return (
      <Segment.Group style={{ marginTop: "1em" }}>
        <Segment>
          <Menu pointing secondary stackable color="blue" size="small" className="lm-nav">
            <Menu.Item
              name="Home"
              icon="home"
              data-testid="nav-home"
              active={path === "/"}
              as={Link}
              to="/"
            />
            <Menu.Item
              name="quote"
              content="Get a Quote"
              icon="calculator"
              data-testid="nav-quote"
              active={path.startsWith("/quote")}
              as={Link}
              to="/quote"
            />
            <Menu.Menu position="right">
              <Menu.Item
                name="Log in"
                icon="sign in"
                active={path.startsWith("/login")}
                as={Link}
                to="/login"
              />
            </Menu.Menu>
          </Menu>
        </Segment>
      </Segment.Group>
    )
  }

  return (
    <Segment.Group style={{ marginTop: "1em" }}>
      <Segment>
        <Menu pointing secondary stackable color="blue" size="small" className="lm-nav">
          <Menu.Item
            name="Home"
            icon="home"
            data-testid="nav-home"
            active={path === "/"}
            as={Link}
            to="/"
          />
          {hasCustomer && (
            <Menu.Item
              name="Policies"
              icon="dashboard"
              data-testid="nav-policies"
              active={path.startsWith("/policies")}
              as={Link}
              to="/policies"
            />
          )}
          <Menu.Item
            name="quote"
              content="Get a Quote"
            icon="calculator"
            data-testid="nav-quote"
            active={path.startsWith("/quote")}
            as={Link}
            to="/quote"
          />
          {hasCustomer && (
            <Fragment>
              <Menu.Item
                name="Claims"
                icon="first aid"
                data-testid="nav-claims"
                active={path.startsWith("/claims")}
                as={Link}
                to="/claims"
              />
              <Menu.Item
                name="Billing"
                icon="credit card"
                data-testid="nav-billing"
                active={path.startsWith("/billing")}
                as={Link}
                to="/billing"
              />
              <Menu.Item
                name="Profile"
                icon="setting"
                data-testid="nav-profile"
                active={path.startsWith("/profile")}
                as={Link}
                to="/profile"
              />
              <Menu.Item
                name="Contact"
                icon="help circle"
                active={path.startsWith("/contact")}
                as={Link}
                to="/contact"
              />
            </Fragment>
          )}
          <Menu.Menu position="right">
            {props.user != null && props.user.email && (
              // Dynatrace RUM captures this element's data-user-email attribute as an event property, and
              // OpenPipeline turns it into the session's user.identifier (deploy/dynatrace/rum/README.md).
              <Menu.Item
                id="lm-signed-in-user"
                data-user-email={props.user.email}
                data-testid="signed-in-user"
                icon="user"
                content={props.user.email}
                title="Signed in"
              />
            )}
            <Menu.Item
              icon="sign out"
              title="Logout"
              aria-label="Logout"
              onClick={async () => {
                await props.actions.logout()
                props.history.push("/")
              }}
            />
          </Menu.Menu>
        </Menu>
      </Segment>
    </Segment.Group>
  )
}

export default withRouter(MenuBar)
