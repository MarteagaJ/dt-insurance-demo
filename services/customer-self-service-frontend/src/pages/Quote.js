// @flow

import React, { Fragment } from "react"
import { Link } from "react-router-dom"
import {
  Button,
  Form,
  Header,
  Message,
  Segment,
  Statistic,
  Table,
} from "semantic-ui-react"
import moment from "moment"
import { getQuoteEstimate } from "../api/newservices"
import { describeServiceError } from "../errorMessages"
import { maybeThrowFrontendError } from "../featureFlags"

const products = [
  { value: "auto", text: "Auto insurance", coverage: 50000 },
  { value: "home", text: "Home insurance", coverage: 500000 },
  { value: "life", text: "Life insurance", coverage: 250000 },
]

export type Props = {
  isAuthenticated: boolean,
  customer: ?Customer,
}

type State = {
  product: string,
  age: string,
  postalCode: string,
  coverage: string,
  isLoading: boolean,
  quote: ?Object,
  error: ?string,
}

function ageFromBirthday(birthday: ?string): string {
  if (!birthday) {
    return ""
  }
  const age = moment().diff(moment(birthday), "years")
  return age > 0 && age < 120 ? String(age) : ""
}

function formatMoney(amount: any, currency: ?string): string {
  const n = Number(amount)
  if (amount == null || isNaN(n)) {
    return "–"
  }
  return `${n.toFixed(2)} ${currency || ""}`.trim()
}

/** Factors may be strings or objects of varying shape; render them robustly. */
function describeFactor(factor: any): { name: string, effect: string, detail: string } {
  if (factor == null || typeof factor !== "object") {
    return { name: String(factor), effect: "", detail: "" }
  }
  const name =
    factor.label || factor.name || factor.factor || factor.key || "Factor"
  let effect = ""
  if (typeof factor.multiplier === "number") {
    effect = `× ${factor.multiplier.toFixed(2)}`
  } else if (typeof factor.weight === "number") {
    effect = `× ${factor.weight.toFixed(2)}`
  } else if (factor.impact != null) {
    effect = String(factor.impact)
  } else if (factor.amount != null) {
    effect = String(factor.amount)
  } else if (factor.value != null) {
    effect =
      typeof factor.value === "number"
        ? String(Math.round(factor.value * 1000) / 1000)
        : String(factor.value)
  }
  return { name: String(name), effect, detail: factor.description || "" }
}

export default class Quote extends React.Component<Props, State> {
  constructor(props: Props) {
    super(props)
    const customer = props.customer
    this.state = {
      product: "auto",
      age: customer ? ageFromBirthday(customer.birthday) : "",
      postalCode: customer ? customer.postalCode || "" : "",
      coverage: String(products[0].coverage),
      isLoading: false,
      quote: null,
      error: null,
    }
  }

  componentDidUpdate(prevProps: Props) {
    const customer = this.props.customer
    if (customer && !prevProps.customer) {
      this.setState((state) => ({
        age: state.age || ageFromBirthday(customer.birthday),
        postalCode: state.postalCode || customer.postalCode || "",
      }))
    }
  }

  onProductChange = (event: SyntheticInputEvent<HTMLSelectElement>) => {
    const product = event.target.value
    const match = products.find((p) => p.value === product)
    this.setState({
      product,
      coverage: match ? String(match.coverage) : this.state.coverage,
    })
    maybeThrowFrontendError("quote", { ...this.state, product })
  }

  onFieldChange = (event: SyntheticInputEvent<HTMLInputElement>) => {
    this.setState({ [event.target.name]: event.target.value })
  }

  onSubmit = async (event: Event) => {
    event.preventDefault()
    const { product, age, postalCode, coverage } = this.state
    maybeThrowFrontendError("quote", this.state)
    this.setState({ isLoading: true, error: null, quote: null })
    try {
      const quote = await getQuoteEstimate({
        product,
        age,
        postalCode,
        coverage,
      })
      this.setState({ quote, isLoading: false })
    } catch (error) {
      this.setState({
        isLoading: false,
        error: describeServiceError(error, "calculate your quote"),
      })
    }
  }

  renderResult() {
    const { quote, error } = this.state
    if (error) {
      return (
        <div data-testid="quote-result" data-status="error">
          <Message error header="Quote not available" content={error} />
        </div>
      )
    }
    if (!quote) {
      return null
    }
    const currency = quote.currency || "CHF"
    const factors = Array.isArray(quote.factors) ? quote.factors : []
    return (
      <div data-testid="quote-result" data-status="success">
        <Segment>
          <Header as="h3">
            Your estimate
            {quote.quoteId && (
              <Header.Subheader>Quote {quote.quoteId}</Header.Subheader>
            )}
          </Header>
          <Statistic.Group widths={quote.riskScore != null ? 3 : 2} size="small">
            <Statistic color="blue">
              <Statistic.Value>
                {formatMoney(quote.monthlyPremium, "")}
              </Statistic.Value>
              <Statistic.Label>{currency} / month</Statistic.Label>
            </Statistic>
            <Statistic>
              <Statistic.Value>
                {formatMoney(quote.annualPremium, "")}
              </Statistic.Value>
              <Statistic.Label>{currency} / year</Statistic.Label>
            </Statistic>
            {quote.riskScore != null && (
              <Statistic>
                <Statistic.Value>
                  {Number(quote.riskScore).toFixed(2)}
                </Statistic.Value>
                <Statistic.Label>Risk score</Statistic.Label>
              </Statistic>
            )}
          </Statistic.Group>
          {factors.length > 0 && (
            <Table compact basic="very" style={{ marginTop: "1.5em" }}>
              <Table.Header>
                <Table.Row>
                  <Table.HeaderCell>Rating factor</Table.HeaderCell>
                  <Table.HeaderCell textAlign="right">Effect</Table.HeaderCell>
                </Table.Row>
              </Table.Header>
              <Table.Body>
                {factors.map((factor, index) => {
                  const { name, effect, detail } = describeFactor(factor)
                  return (
                    <Table.Row key={index}>
                      <Table.Cell>
                        {name}
                        {detail && (
                          <div style={{ color: "#888", fontSize: "0.9em" }}>
                            {detail}
                          </div>
                        )}
                      </Table.Cell>
                      <Table.Cell textAlign="right">{effect}</Table.Cell>
                    </Table.Row>
                  )
                })}
              </Table.Body>
            </Table>
          )}
          <p style={{ color: "#888", marginTop: "1em" }}>
            This is a non-binding estimate.{" "}
            {this.props.isAuthenticated ? (
              <Link to="/policies/new-insurance-quote-request">
                Request a binding offer.
              </Link>
            ) : (
              <Link to="/signup">Sign up to request a binding offer.</Link>
            )}
          </p>
        </Segment>
      </div>
    )
  }

  render() {
    const { product, age, postalCode, coverage, isLoading } = this.state
    return (
      <Fragment>
        <Segment>
          <Header as="h3">
            Get a Quote
            <Header.Subheader>
              Get an instant, non-binding premium estimate.
            </Header.Subheader>
          </Header>
          <Form onSubmit={this.onSubmit} loading={isLoading}>
            <Form.Field>
              <label htmlFor="quote-product">Product</label>
              <select
                id="quote-product"
                name="product"
                className="ui dropdown"
                data-testid="quote-product"
                value={product}
                onChange={this.onProductChange}
              >
                {products.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.text}
                  </option>
                ))}
              </select>
            </Form.Field>
            <Form.Group widths="equal">
              <Form.Field required>
                <label htmlFor="quote-age">Age</label>
                <input
                  id="quote-age"
                  name="age"
                  type="number"
                  min="16"
                  max="99"
                  placeholder="Age"
                  data-testid="quote-age"
                  value={age}
                  onChange={this.onFieldChange}
                  required
                />
              </Form.Field>
              <Form.Field required>
                <label htmlFor="quote-postal">Postal Code</label>
                <input
                  id="quote-postal"
                  name="postalCode"
                  type="text"
                  placeholder="Postal Code"
                  data-testid="quote-postal"
                  value={postalCode}
                  onChange={this.onFieldChange}
                  required
                />
              </Form.Field>
            </Form.Group>
            <Form.Field>
              <label htmlFor="quote-coverage">Coverage amount (CHF)</label>
              <input
                id="quote-coverage"
                name="coverage"
                type="number"
                min="1000"
                step="1000"
                data-testid="quote-coverage"
                value={coverage}
                onChange={this.onFieldChange}
              />
            </Form.Field>
            <Button
              primary
              type="submit"
              data-testid="quote-submit"
              disabled={isLoading}
              loading={isLoading}
              content="Calculate premium"
            />
          </Form>
        </Segment>
        {this.renderResult()}
      </Fragment>
    )
  }
}
