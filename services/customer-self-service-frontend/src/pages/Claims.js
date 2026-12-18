// @flow

import React, { Fragment } from "react"
import {
  Button,
  Form,
  Header,
  Label,
  List,
  Loader,
  Message,
  Segment,
  Table,
} from "semantic-ui-react"
import moment from "moment"
import { getClaims, fileClaim } from "../api/newservices"
import errorMessages, { describeServiceError } from "../errorMessages"
import { maybeThrowFrontendError } from "../featureFlags"

const claimTypes = [
  { value: "auto", text: "Auto (vehicle damage, accident)" },
  { value: "home", text: "Home (property, theft, water damage)" },
  { value: "life", text: "Life" },
  { value: "health", text: "Health (medical expenses)" },
]

export type Props = {
  customer: Customer,
  policies: ?[Policy],
  isFetchingPolicies: boolean,
  policiesFetchError: ?Error,
  actions: {
    fetchPolicies: (customerId: CustomerId) => Promise<void>,
  },
}

type State = {
  claims: ?Array<Object>,
  isLoadingClaims: boolean,
  claimsError: ?string,
  policyId: string,
  claimType: string,
  amount: string,
  description: string,
  incidentDate: string,
  isSubmitting: boolean,
  result: ?Object,
  submitError: ?string,
}

/** Guesses the claim type from a policy type such as "Car Insurance". */
function claimTypeForPolicy(policy: ?Policy): ?string {
  const type = ((policy && policy.policyType) || "").toLowerCase()
  if (/car|auto|vehicle|motor/.test(type)) return "auto"
  if (/home|house|property|household/.test(type)) return "home"
  if (/life/.test(type)) return "life"
  if (/health|medical/.test(type)) return "health"
  return null
}

function claimId(claim: Object): string {
  return String(claim.claimId || claim.id || claim.claim_id || "")
}

function claimStatus(claim: Object): string {
  return String(claim.status || claim.decision || "submitted")
}

function statusColor(status: string): ?string {
  const s = status.toLowerCase()
  if (/approv|paid|settled|accept/.test(s)) return "green"
  if (/reject|denied|declin|fail/.test(s)) return "red"
  if (/review|pending|investigat|open|submitted/.test(s)) return "yellow"
  return null
}

function formatDate(str: ?string): string {
  return str ? moment(str).format("DD. MMM YYYY") : "–"
}

function formatAmount(amount: any, currency: ?string): string {
  const n = Number(amount)
  return amount == null || isNaN(n)
    ? "–"
    : `${n.toFixed(2)} ${currency || "CHF"}`
}

export default class Claims extends React.Component<Props, State> {
  state = {
    claims: null,
    isLoadingClaims: false,
    claimsError: null,
    policyId: "",
    claimType: "auto",
    amount: "",
    description: "",
    incidentDate: moment().subtract(3, "days").format("YYYY-MM-DD"),
    isSubmitting: false,
    result: null,
    submitError: null,
  }

  componentDidMount() {
    const { policies, isFetchingPolicies, customer } = this.props
    if (policies == null && !isFetchingPolicies) {
      this.props.actions.fetchPolicies(customer.customerId)
    } else {
      this.selectDefaultPolicy()
    }
    this.loadClaims()
  }

  componentDidUpdate(prevProps: Props) {
    if (this.props.policies !== prevProps.policies) {
      this.selectDefaultPolicy()
    }
  }

  selectDefaultPolicy() {
    const policies = this.props.policies || []
    if (policies.length > 0 && !this.state.policyId) {
      const policy = policies[0]
      this.setState({
        policyId: policy.policyId,
        claimType: claimTypeForPolicy(policy) || this.state.claimType,
      })
    }
  }

  loadClaims = async () => {
    this.setState({ isLoadingClaims: true, claimsError: null })
    try {
      const claims = await getClaims(this.props.customer.customerId)
      this.setState({ claims, isLoadingClaims: false })
    } catch (error) {
      this.setState({
        isLoadingClaims: false,
        claimsError: describeServiceError(error, "load your claims"),
      })
    }
  }

  onPolicyChange = (event: SyntheticInputEvent<HTMLSelectElement>) => {
    const policyId = event.target.value
    const policy = (this.props.policies || []).find(
      (p) => p.policyId === policyId
    )
    this.setState({
      policyId,
      claimType: claimTypeForPolicy(policy) || this.state.claimType,
    })
    maybeThrowFrontendError("claims", { ...this.state, policyId })
  }

  onFieldChange = (
    event: SyntheticInputEvent<HTMLInputElement | HTMLSelectElement>
  ) => {
    const { name, value } = event.target
    this.setState({ [name]: value })
    if (name === "claimType") {
      maybeThrowFrontendError("claims", { ...this.state, claimType: value })
    }
  }

  onSubmit = async (event: Event) => {
    event.preventDefault()
    const { policyId, claimType, amount, description, incidentDate } =
      this.state
    maybeThrowFrontendError("claims", this.state)
    this.setState({ isSubmitting: true, submitError: null, result: null })
    try {
      const result = await fileClaim({
        customerId: this.props.customer.customerId,
        policyId,
        claimType,
        amount: parseFloat(amount),
        description,
        incidentDate,
      })
      this.setState({
        result,
        isSubmitting: false,
        amount: "",
        description: "",
      })
      this.loadClaims()
    } catch (error) {
      this.setState({
        isSubmitting: false,
        submitError: describeServiceError(error, "file your claim"),
      })
    }
  }

  renderResult() {
    const { result, submitError } = this.state
    if (submitError) {
      return (
        <div data-testid="claim-result" data-status="error">
          <Message error header="Claim not filed" content={submitError} />
        </div>
      )
    }
    if (!result) {
      return null
    }
    const status = claimStatus(result)
    const decision = result.decision || result.fraudDecision
    const score =
      result.fraudScore != null ? result.fraudScore : result.fraud_score
    const reasons = Array.isArray(result.reasons)
      ? result.reasons
      : Array.isArray(result.fraudReasons)
      ? result.fraudReasons
      : []
    const color = statusColor(status)
    return (
      <div data-testid="claim-result" data-status="success">
        <Message
          success={color === "green"}
          warning={color === "yellow"}
          error={color === "red"}
          info={color == null}
        >
          <Message.Header>
            Claim {claimId(result)} received – status: {status}
          </Message.Header>
          <List bulleted>
            {decision && decision !== status && (
              <List.Item>Decision: {decision}</List.Item>
            )}
            {score != null && !isNaN(Number(score)) && (
              <List.Item>
                Automated assessment score: {Number(score).toFixed(2)}
              </List.Item>
            )}
            {result.payoutId && (
              <List.Item>Payout reference: {result.payoutId}</List.Item>
            )}
            {reasons.map((reason, index) => (
              <List.Item key={index}>{String(reason)}</List.Item>
            ))}
          </List>
        </Message>
      </div>
    )
  }

  renderForm() {
    const { policies, isFetchingPolicies, policiesFetchError } = this.props
    const {
      policyId,
      claimType,
      amount,
      description,
      incidentDate,
      isSubmitting,
    } = this.state
    const policyList = policies || []

    return (
      <Segment>
        <Header as="h3">
          File a claim
          <Header.Subheader>
            Tell us what happened and we will take care of the rest.
          </Header.Subheader>
        </Header>
        {policiesFetchError && (
          <Message
            warning
            content={errorMessages.policyManagementBackendNotAvailable}
          />
        )}
        {!isFetchingPolicies && !policiesFetchError && policyList.length === 0 && (
          <Message
            info
            content="You do not have an insurance policy yet, so there is nothing to claim against."
          />
        )}
        <Form onSubmit={this.onSubmit} loading={isSubmitting}>
          <Form.Group widths="equal">
            <Form.Field required>
              <label htmlFor="claim-policy">Policy</label>
              <select
                id="claim-policy"
                name="policyId"
                className="ui dropdown"
                data-testid="claim-policy"
                value={policyId}
                onChange={this.onPolicyChange}
                disabled={isFetchingPolicies}
                required
              >
                {policyList.length === 0 && (
                  <option value="">
                    {isFetchingPolicies ? "Loading policies…" : "No policies"}
                  </option>
                )}
                {policyList.map((policy) => (
                  <option key={policy.policyId} value={policy.policyId}>
                    {`${policy.policyType} (${policy.policyId})`}
                  </option>
                ))}
              </select>
            </Form.Field>
            <Form.Field required>
              <label htmlFor="claim-type">Claim type</label>
              <select
                id="claim-type"
                name="claimType"
                className="ui dropdown"
                data-testid="claim-type"
                value={claimType}
                onChange={this.onFieldChange}
              >
                {claimTypes.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.text}
                  </option>
                ))}
              </select>
            </Form.Field>
          </Form.Group>
          <Form.Group widths="equal">
            <Form.Field required>
              <label htmlFor="claim-amount">Amount (CHF)</label>
              <input
                id="claim-amount"
                name="amount"
                type="number"
                min="1"
                step="0.01"
                placeholder="e.g. 1250"
                data-testid="claim-amount"
                value={amount}
                onChange={this.onFieldChange}
                required
              />
            </Form.Field>
            <Form.Field required>
              <label htmlFor="claim-incident-date">Incident date</label>
              <input
                id="claim-incident-date"
                name="incidentDate"
                type="date"
                max={moment().format("YYYY-MM-DD")}
                data-testid="claim-incident-date"
                value={incidentDate}
                onChange={this.onFieldChange}
                required
              />
            </Form.Field>
          </Form.Group>
          <Form.Field required>
            <label htmlFor="claim-description">What happened?</label>
            <textarea
              id="claim-description"
              name="description"
              rows={3}
              placeholder="Describe the incident"
              data-testid="claim-description"
              value={description}
              onChange={this.onFieldChange}
              required
            />
          </Form.Field>
          <Button
            primary
            type="submit"
            data-testid="claim-submit"
            disabled={isSubmitting || !policyId}
            loading={isSubmitting}
            content="Submit claim"
          />
        </Form>
      </Segment>
    )
  }

  renderClaims() {
    const { claims, isLoadingClaims, claimsError } = this.state
    return (
      <Segment>
        <Header as="h3">My claims</Header>
        {isLoadingClaims && claims == null && <Loader active inline="centered" />}
        {claimsError && <Message error header="Error" content={claimsError} />}
        {claims != null && claims.length === 0 && (
          <p>You have not filed any claims yet.</p>
        )}
        {claims != null && claims.length > 0 && (
          <Table compact celled data-testid="claim-list">
            <Table.Header>
              <Table.Row>
                <Table.HeaderCell>Claim</Table.HeaderCell>
                <Table.HeaderCell>Type</Table.HeaderCell>
                <Table.HeaderCell>Incident</Table.HeaderCell>
                <Table.HeaderCell textAlign="right">Amount</Table.HeaderCell>
                <Table.HeaderCell>Status</Table.HeaderCell>
              </Table.Row>
            </Table.Header>
            <Table.Body>
              {claims.map((claim, index) => {
                const status = claimStatus(claim)
                return (
                  <Table.Row key={claimId(claim) || index}>
                    <Table.Cell>{claimId(claim)}</Table.Cell>
                    <Table.Cell>{claim.claimType || claim.claim_type}</Table.Cell>
                    <Table.Cell>
                      {formatDate(claim.incidentDate || claim.incident_date)}
                    </Table.Cell>
                    <Table.Cell textAlign="right">
                      {formatAmount(claim.amount, claim.currency)}
                    </Table.Cell>
                    <Table.Cell>
                      <Label size="small" color={statusColor(status) || undefined}>
                        {status}
                      </Label>
                    </Table.Cell>
                  </Table.Row>
                )
              })}
            </Table.Body>
          </Table>
        )}
      </Segment>
    )
  }

  render() {
    return (
      <Fragment>
        {this.renderForm()}
        {this.renderResult()}
        {this.renderClaims()}
      </Fragment>
    )
  }
}
