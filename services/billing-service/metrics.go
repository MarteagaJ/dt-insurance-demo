package main

import (
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/metric"
)

const meterName = "lakeside-mutual/billing-service"

type billingMetrics struct {
	payments        metric.Int64Counter
	paymentAmount   metric.Float64Histogram
	gatewayDuration metric.Float64Histogram
}

func newBillingMetrics() (*billingMetrics, error) {
	meter := otel.Meter(meterName)

	payments, err := meter.Int64Counter("billing.payments",
		metric.WithDescription("Premium payments and claim payouts processed, by method (card, ach, payout) and status"),
		metric.WithUnit("{payment}"))
	if err != nil {
		return nil, err
	}
	amount, err := meter.Float64Histogram("billing.payment.amount",
		metric.WithDescription("Amount of successful payments and payouts (currency in the currency attribute)"),
		metric.WithUnit("{amount}"),
		metric.WithExplicitBucketBoundaries(10, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000))
	if err != nil {
		return nil, err
	}
	gatewayDuration, err := meter.Float64Histogram("billing.gateway.duration",
		metric.WithDescription("Duration of payment-gateway calls"),
		metric.WithUnit("ms"),
		metric.WithExplicitBucketBoundaries(25, 50, 100, 250, 500, 1000, 2500, 5000, 7500, 10000))
	if err != nil {
		return nil, err
	}
	return &billingMetrics{payments: payments, paymentAmount: amount, gatewayDuration: gatewayDuration}, nil
}
