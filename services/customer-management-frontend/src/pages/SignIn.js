// @flow

import * as React from "react"
import { Button, Form, Header, Segment } from "semantic-ui-react"
import { type RouterHistory } from "react-router-dom"
import { STAFF, getStaffUser, setStaffUser } from "../staff"

export type Props = { history: RouterHistory }

type State = { email: string }

// Demo sign-in: pick an agent from the roster (no password). See ../staff.js.
export default class SignIn extends React.Component<Props, State> {
  state = { email: (getStaffUser() || STAFF[0]).email }

  onSubmit = (event: Event) => {
    event.preventDefault()
    setStaffUser(this.state.email)
    this.props.history.push("/")
  }

  render() {
    return (
      <Segment>
        <Header as="h3" content="Sign in to the agent console" />
        <Form onSubmit={this.onSubmit}>
          <Form.Field>
            <label htmlFor="staff-select">Agent</label>
            <select
              id="staff-select"
              name="staff"
              data-testid="staff-select"
              value={this.state.email}
              onChange={e => this.setState({ email: e.target.value })}
            >
              {STAFF.map(s => (
                <option key={s.email} value={s.email}>
                  {s.name} ({s.email})
                </option>
              ))}
            </select>
          </Form.Field>
          <Button primary type="submit" data-testid="staff-signin">
            Sign in
          </Button>
        </Form>
      </Segment>
    )
  }
}
