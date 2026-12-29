// @flow

import React from "react"
import { Menu, Segment } from "semantic-ui-react"
import {
  Link,
  withRouter,
  type Location,
  type RouterHistory,
} from "react-router-dom"
import { getStaffUser, clearStaffUser } from "../staff"

export type Props = {
  location: Location,
  history: RouterHistory,
}

const MenuBar = (props: Props) => {
  // withRouter re-renders this on every navigation, so the sign-in state stays current.
  const staff = getStaffUser()
  return (
    <Segment.Group style={{ marginTop: "1em" }}>
      <Segment>
        <Menu pointing secondary color="blue">
          <Menu.Item
            name="Home"
            icon="dashboard"
            active={props.location.pathname === "/"}
            as={Link}
            to="/"
          />
          <Menu.Menu position="right">
            {staff != null ? (
              <React.Fragment>
                {/* Dynatrace RUM captures data-user-email as an event property for the session's user.identifier
                    (deploy/dynatrace/rum/README.md). */}
                <Menu.Item
                  id="lm-signed-in-user"
                  data-user-email={staff.email}
                  data-testid="signed-in-user"
                  icon="user"
                  content={staff.name}
                  title={staff.email}
                />
                <Menu.Item
                  icon="sign out"
                  title="Sign out"
                  aria-label="Sign out"
                  data-testid="staff-signout"
                  onClick={() => {
                    clearStaffUser()
                    props.history.push("/signin")
                  }}
                />
              </React.Fragment>
            ) : (
              <Menu.Item
                name="Sign in"
                icon="sign in"
                data-testid="nav-signin"
                active={props.location.pathname === "/signin"}
                as={Link}
                to="/signin"
              />
            )}
          </Menu.Menu>
        </Menu>
      </Segment>
    </Segment.Group>
  )
}

export default withRouter(MenuBar)
