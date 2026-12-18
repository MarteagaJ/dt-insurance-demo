package com.lakesidemutual.policymanagement.infrastructure;

import java.math.BigDecimal;
import java.time.Duration;
import java.util.Map;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.web.client.RestTemplateBuilder;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

/**
 * Client for the quote-rating-service ({@code POST {QUOTE_SERVICE_URL}/api/quotes/rate}).
 * The RestTemplate is built from Spring's RestTemplateBuilder so that OneAgent and the OTel agent trace the call.
 */
@Component
public class QuoteRatingClient {
	/** The subset of the rating response that the policy management backend uses. */
	public static final class RatedQuote {
		private final String quoteId;
		private final BigDecimal monthlyPremium;
		private final String currency;

		public RatedQuote(String quoteId, BigDecimal monthlyPremium, String currency) {
			this.quoteId = quoteId;
			this.monthlyPremium = monthlyPremium;
			this.currency = currency;
		}

		public String getQuoteId() {
			return quoteId;
		}

		public BigDecimal getMonthlyPremium() {
			return monthlyPremium;
		}

		public String getCurrency() {
			return currency;
		}
	}

	private final RestTemplate restTemplate;
	private final String rateUrl;

	public QuoteRatingClient(RestTemplateBuilder restTemplateBuilder, @Value("${quoteservice.url}") String quoteServiceUrl) {
		this.restTemplate = restTemplateBuilder
				.setConnectTimeout(Duration.ofSeconds(2))
				.setReadTimeout(Duration.ofSeconds(10))
				.build();
		String baseUrl = quoteServiceUrl == null ? "" : quoteServiceUrl.trim();
		while (baseUrl.endsWith("/")) {
			baseUrl = baseUrl.substring(0, baseUrl.length() - 1);
		}
		this.rateUrl = baseUrl + "/api/quotes/rate";
	}

	/**
	 * Calls the rating engine. The request body follows the contract:
	 * {@code {customerId?, product, insuranceType?, coverageAmount, deductible, age?, postalCode?}}.
	 *
	 * @throws IllegalStateException if the response does not contain a usable monthly premium
	 * @throws org.springframework.web.client.RestClientException if the call fails
	 */
	public RatedQuote rate(Map<String, Object> request) {
		@SuppressWarnings("unchecked")
		Map<String, Object> response = restTemplate.postForObject(rateUrl, request, Map.class);
		if (response == null) {
			throw new IllegalStateException("Empty response from quote-rating-service");
		}

		Object premium = response.get("monthlyPremium");
		if (!(premium instanceof Number) && !(premium instanceof String)) {
			throw new IllegalStateException("quote-rating-service response has no monthlyPremium");
		}

		BigDecimal monthlyPremium;
		try {
			monthlyPremium = new BigDecimal(premium.toString());
		} catch (NumberFormatException e) {
			throw new IllegalStateException("quote-rating-service returned an invalid monthlyPremium: " + premium);
		}

		Object quoteId = response.get("quoteId");
		Object currency = response.get("currency");
		return new RatedQuote(quoteId == null ? null : quoteId.toString(), monthlyPremium, currency == null ? null : currency.toString());
	}
}
