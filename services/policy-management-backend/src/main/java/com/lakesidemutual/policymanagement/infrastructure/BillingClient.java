package com.lakesidemutual.policymanagement.infrastructure;

import java.math.BigDecimal;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;

import jakarta.annotation.PreDestroy;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.web.client.RestTemplateBuilder;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

/**
 * Client for the billing-service. After a policy has been created, the policy management backend opens the first
 * premium invoice with {@code POST {BILLING_SERVICE_URL}/api/invoices}. The call is asynchronous and failure-tolerant:
 * an unavailable billing service never breaks policy creation.
 */
@Component
public class BillingClient {
	private final Logger logger = LoggerFactory.getLogger(this.getClass());

	private final RestTemplate restTemplate;
	private final String invoicesUrl;
	private final ExecutorService executor = Executors.newFixedThreadPool(2, runnable -> {
		Thread thread = new Thread(runnable, "billing-client");
		thread.setDaemon(true);
		return thread;
	});

	public BillingClient(RestTemplateBuilder restTemplateBuilder, @Value("${billingservice.url}") String billingServiceUrl) {
		this.restTemplate = restTemplateBuilder
				.setConnectTimeout(Duration.ofSeconds(2))
				.setReadTimeout(Duration.ofSeconds(10))
				.build();
		String baseUrl = billingServiceUrl == null ? "" : billingServiceUrl.trim();
		while (baseUrl.endsWith("/")) {
			baseUrl = baseUrl.substring(0, baseUrl.length() - 1);
		}
		this.invoicesUrl = baseUrl + "/api/invoices";
	}

	/** Opens the first (monthly) premium invoice for a new policy in the background. */
	public void openFirstInvoiceAsync(String customerId, String policyId, BigDecimal amount, String currency) {
		final Map<String, Object> invoice = new LinkedHashMap<>();
		invoice.put("customerId", customerId);
		invoice.put("policyId", policyId);
		invoice.put("amount", amount);
		invoice.put("currency", currency);
		try {
			executor.execute(() -> {
				try {
					restTemplate.postForObject(invoicesUrl, invoice, String.class);
					logger.info("Opened the first premium invoice for policy {} ({} {})", policyId, amount, currency);
				} catch (Exception e) {
					logger.warn("Failed to open the first premium invoice for policy {} at {}: {}", policyId, invoicesUrl, e.getMessage());
				}
			});
		} catch (RejectedExecutionException e) {
			logger.warn("Failed to schedule the invoice creation for policy {}: {}", policyId, e.getMessage());
		}
	}

	@PreDestroy
	public void shutdown() {
		executor.shutdown();
	}
}
