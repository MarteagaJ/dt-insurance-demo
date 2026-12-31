// @flow

import React, { Fragment } from "react"
import {
  Button,
  Header,
  Label,
  Loader,
  Message,
  Segment,
  Table,
} from "semantic-ui-react"
import moment from "moment"
import { getInvoices, payInvoice } from "../api/newservices"
import { describeServiceError } from "../errorMessages"

export type Props = {
  customer: Customer,
}

type Result = {
  ok: boolean,
  invoiceId: string,
  message: string,
}

type State = {
  invoices: ?Array<Object>,
  isLoading: boolean,
  loadError: ?string,
  payingInvoiceId: ?string,
  result: ?Result,
}

function invoiceId(invoice: Object): string {
  return String(invoice.invoiceId || invoice.id || invoice.invoice_id || "")
}

function invoiceStatus(invoice: Object): string {
  return String(invoice.status || (invoice.paid ? "paid" : "open"))
}

function isPaid(invoice: Object): boolean {
  if (invoice.paid === true) return true
  return /^(paid|settled|closed|cancel)/i.test(invoiceStatus(invoice))
}

// Autopay invoices are charged by billing-service on the due date; customers pay
// the others themselves. Collecting (autopay in progress) and suspended (grace
// period over) invoices cannot be paid here.
function canPay(invoice: Object): boolean {
  const status = invoiceStatus(invoice)
  if (isPaid(invoice) || /^(collecting|suspended)/i.test(status)) return false
  return invoice.collectionMethod !== "autopay" || /^overdue/i.test(status)
}

function statusColor(invoice: Object): string {
  const status = invoiceStatus(invoice)
  if (isPaid(invoice)) return "green"
  if (/^overdue/i.test(status)) return "red"
  if (/^suspended/i.test(status)) return "grey"
  return "orange"
}

function formatAmount(amount: any, currency: ?string): string {
  const n = Number(amount)
  return amount == null || isNaN(n)
    ? "–"
    : `${n.toFixed(2)} ${currency || "CHF"}`
}

function formatDate(str: ?string): string {
  return str ? moment(str).format("DD. MMM YYYY") : "–"
}

export default class Billing extends React.Component<Props, State> {
  state = {
    invoices: null,
    isLoading: false,
    loadError: null,
    payingInvoiceId: null,
    result: null,
  }

  componentDidMount() {
    this.loadInvoices()
  }

  loadInvoices = async () => {
    this.setState({ isLoading: true, loadError: null })
    try {
      const invoices = await getInvoices(this.props.customer.customerId)
      this.setState({ invoices, isLoading: false })
    } catch (error) {
      this.setState({
        invoices: this.state.invoices || [],
        isLoading: false,
        loadError: describeServiceError(error, "load your invoices"),
      })
    }
  }

  pay = async (invoice: Object) => {
    const id = invoiceId(invoice)
    this.setState({ payingInvoiceId: id, result: null })
    try {
      const payment = await payInvoice({
        invoiceId: id,
        customerId: this.props.customer.customerId,
        amount: Number(invoice.amount),
        method: "card",
      })
      const status = String((payment && payment.status) || "succeeded")
      const ok = !/fail|declin|reject|error/i.test(status)
      const reference = payment && (payment.paymentId || payment.id)
      this.setState({
        payingInvoiceId: null,
        result: {
          ok,
          invoiceId: id,
          message: ok
            ? `Payment of ${formatAmount(
                invoice.amount,
                invoice.currency
              )} for invoice ${id} was successful${
                reference ? ` (reference ${reference})` : ""
              }. Thank you!`
            : `Your card payment for invoice ${id} was declined (status: ${status}). Please try again later.`,
        },
      })
      this.loadInvoices()
    } catch (error) {
      this.setState({
        payingInvoiceId: null,
        result: {
          ok: false,
          invoiceId: id,
          message: describeServiceError(error, `process the payment for invoice ${id}`),
        },
      })
    }
  }

  renderResult() {
    const { result } = this.state
    if (!result) {
      return null
    }
    return (
      <div
        data-testid="billing-result"
        data-status={result.ok ? "success" : "error"}
      >
        <Message
          success={result.ok}
          error={!result.ok}
          header={result.ok ? "Payment successful" : "Payment failed"}
          content={result.message}
        />
      </div>
    )
  }

  render() {
    const { invoices, isLoading, loadError, payingInvoiceId } = this.state
    const list = invoices || []
    return (
      <Fragment>
        {this.renderResult()}
        <Segment>
          <Header as="h3">
            Billing
            <Header.Subheader>
              Your premium invoices. Autopay invoices are charged on the due
              date; you can pay the others by card.
            </Header.Subheader>
          </Header>
          {isLoading && invoices == null && <Loader active inline="centered" />}
          {loadError && <Message error header="Error" content={loadError} />}
          {invoices != null && (
            <Table compact celled data-testid="billing-invoice-list">
              <Table.Header>
                <Table.Row>
                  <Table.HeaderCell>Invoice</Table.HeaderCell>
                  <Table.HeaderCell>Due</Table.HeaderCell>
                  <Table.HeaderCell textAlign="right">Amount</Table.HeaderCell>
                  <Table.HeaderCell>Status</Table.HeaderCell>
                  <Table.HeaderCell />
                </Table.Row>
              </Table.Header>
              <Table.Body>
                {list.length === 0 && (
                  <Table.Row>
                    <Table.Cell colSpan="5">
                      You have no invoices at the moment.
                    </Table.Cell>
                  </Table.Row>
                )}
                {list.map((invoice, index) => {
                  const id = invoiceId(invoice)
                  const payable = canPay(invoice)
                  return (
                    <Table.Row key={id || index} data-testid="billing-invoice">
                      <Table.Cell>
                        {id}
                        {invoice.policyId && (
                          <div style={{ color: "#888", fontSize: "0.9em" }}>
                            Policy {invoice.policyId}
                          </div>
                        )}
                      </Table.Cell>
                      <Table.Cell>
                        {formatDate(invoice.dueDate || invoice.due_date || invoice.createdAt)}
                        {invoice.dueDate && (
                          <div style={{ color: "#888", fontSize: "0.9em" }}>
                            {moment(invoice.dueDate).format("HH:mm")}
                          </div>
                        )}
                      </Table.Cell>
                      <Table.Cell textAlign="right">
                        {formatAmount(invoice.amount, invoice.currency)}
                      </Table.Cell>
                      <Table.Cell>
                        <Label size="small" color={statusColor(invoice)}>
                          {invoiceStatus(invoice)}
                        </Label>
                        {invoice.collectionMethod === "autopay" && (
                          <div style={{ color: "#888", fontSize: "0.9em" }}>
                            Autopay
                          </div>
                        )}
                      </Table.Cell>
                      <Table.Cell collapsing>
                        {payable && (
                          <Button
                            primary
                            size="small"
                            icon="credit card"
                            content="Pay"
                            data-testid="billing-pay-button"
                            data-invoice-id={id}
                            loading={payingInvoiceId === id}
                            disabled={payingInvoiceId != null}
                            onClick={() => this.pay(invoice)}
                          />
                        )}
                      </Table.Cell>
                    </Table.Row>
                  )
                })}
              </Table.Body>
            </Table>
          )}
        </Segment>
      </Fragment>
    )
  }
}
