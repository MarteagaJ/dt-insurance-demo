package com.lakesidemutual.policymanagement.interfaces;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.LocalDate;
import java.time.Period;
import java.time.ZoneId;
import java.util.Calendar;
import java.util.Currency;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;

import jakarta.annotation.PreDestroy;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import com.lakesidemutual.policymanagement.domain.insurancequoterequest.CustomerInfoEntity;
import com.lakesidemutual.policymanagement.domain.insurancequoterequest.InsuranceOptionsEntity;
import com.lakesidemutual.policymanagement.domain.insurancequoterequest.InsuranceQuoteRequestAggregateRoot;
import com.lakesidemutual.policymanagement.domain.insurancequoterequest.RequestStatus;
import com.lakesidemutual.policymanagement.domain.policy.MoneyAmount;
import com.lakesidemutual.policymanagement.infrastructure.CustomerCoreRemoteProxy;
import com.lakesidemutual.policymanagement.infrastructure.InsuranceQuoteRequestRepository;
import com.lakesidemutual.policymanagement.infrastructure.QuoteRatingClient;
import com.lakesidemutual.policymanagement.interfaces.dtos.customer.CustomerDto;
import com.lakesidemutual.policymanagement.interfaces.dtos.insurancequoterequest.InsuranceQuoteResponseDto;
import com.lakesidemutual.policymanagement.interfaces.dtos.policy.MoneyAmountDto;

/**
 * AutoQuoteResponder answers new insurance quote requests automatically when {@code AUTO_QUOTE_RESPONSE=true}
 * (docs/ARCHITECTURE.md section 4, flow 2). A short moment after a request has been stored, it asks the
 * quote-rating-service for a premium and then responds through the same code path that the underwriter UI uses
 * ({@link InsuranceQuoteRequestProcessingResource#respondToInsuranceQuoteRequest}). If the rating service fails,
 * a locally computed premium is used instead.
 */
@Component
public class AutoQuoteResponder {
	private final Logger logger = LoggerFactory.getLogger(this.getClass());

	@Value("${autoquote.enabled:true}")
	private boolean enabled;

	@Value("${autoquote.minDelayMs:1000}")
	private long minDelayMs;

	@Value("${autoquote.maxDelayMs:3000}")
	private long maxDelayMs;

	/**
	 * How long an automatic quote stays valid. Real quotes are valid for about 30 days (43200 minutes); the demo
	 * compresses that to 60 minutes so quotes that customers walk away from expire within the Business Flow's
	 * monitoring timeframe (QUOTE_VALIDITY_MINUTES).
	 */
	@Value("${autoquote.validityMinutes:60}")
	private int validityMinutes;

	@Autowired
	private InsuranceQuoteRequestRepository insuranceQuoteRequestRepository;

	@Autowired
	private InsuranceQuoteRequestProcessingResource insuranceQuoteRequestProcessingResource;

	@Autowired
	private QuoteRatingClient quoteRatingClient;

	@Autowired
	private CustomerCoreRemoteProxy customerCoreRemoteProxy;

	private final ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(2, runnable -> {
		Thread thread = new Thread(runnable, "auto-quote-responder");
		thread.setDaemon(true);
		return thread;
	});

	/** Called by the quote request consumer after a new request has been stored. */
	public void onInsuranceQuoteRequestReceived(Long insuranceQuoteRequestId) {
		if (!enabled || insuranceQuoteRequestId == null) {
			return;
		}

		long delay = minDelayMs;
		if (maxDelayMs > minDelayMs) {
			delay = ThreadLocalRandom.current().nextLong(minDelayMs, maxDelayMs + 1);
		}

		try {
			scheduler.schedule(() -> respond(insuranceQuoteRequestId), Math.max(0, delay), TimeUnit.MILLISECONDS);
		} catch (RejectedExecutionException e) {
			logger.warn("Could not schedule the automatic response to insurance quote request {}: {}", insuranceQuoteRequestId, e.getMessage());
		}
	}

	private void respond(Long id) {
		try {
			Optional<InsuranceQuoteRequestAggregateRoot> optRequest = insuranceQuoteRequestRepository.findById(id);
			if (!optRequest.isPresent()) {
				logger.warn("Automatic quote: insurance quote request {} not found", id);
				return;
			}

			InsuranceQuoteRequestAggregateRoot request = optRequest.get();
			if (request.getStatus() != RequestStatus.REQUEST_SUBMITTED) {
				logger.info("Automatic quote: insurance quote request {} is already in status {}, skipping", id, request.getStatus());
				return;
			}

			InsuranceOptionsEntity options = request.getInsuranceOptions();
			CustomerInfoEntity customerInfo = request.getCustomerInfo();
			String insuranceType = options.getInsuranceType() == null ? "" : options.getInsuranceType().getName();
			String product = toProduct(insuranceType);
			MoneyAmount deductible = options.getDeductible();
			BigDecimal deductibleAmount = deductible != null && deductible.getAmount() != null ? deductible.getAmount() : BigDecimal.ZERO;
			Currency requestCurrency = deductible != null && deductible.getCurrency() != null ? deductible.getCurrency() : Currency.getInstance("CHF");
			BigDecimal coverageAmount = defaultCoverage(product);
			String customerId = customerInfo.getCustomerId() == null ? null : customerInfo.getCustomerId().getId();
			String postalCode = customerInfo.getContactAddress() == null ? null : customerInfo.getContactAddress().getPostalCode();
			Integer age = lookUpAge(customerInfo);

			Map<String, Object> rateRequest = new LinkedHashMap<>();
			rateRequest.put("customerId", customerId);
			rateRequest.put("product", product);
			rateRequest.put("insuranceType", insuranceType);
			rateRequest.put("coverageAmount", coverageAmount);
			rateRequest.put("deductible", deductibleAmount);
			if (age != null) {
				rateRequest.put("age", age);
			}
			if (postalCode != null) {
				rateRequest.put("postalCode", postalCode);
			}

			BigDecimal monthlyPremium;
			Currency premiumCurrency = requestCurrency;
			try {
				QuoteRatingClient.RatedQuote quote = quoteRatingClient.rate(rateRequest);
				monthlyPremium = quote.getMonthlyPremium();
				premiumCurrency = toCurrency(quote.getCurrency(), requestCurrency);
				logger.info("Automatic quote: quote-rating-service rated request {} ({}) at {} {} per month (quoteId={})",
						id, product, monthlyPremium, premiumCurrency, quote.getQuoteId());
			} catch (Exception e) {
				monthlyPremium = localPremium(product, coverageAmount, deductibleAmount, age);
				logger.warn("Automatic quote: quote-rating-service failed for request {} ({}); using the local premium {} {}",
						id, e.getMessage(), monthlyPremium, premiumCurrency);
			}

			monthlyPremium = monthlyPremium.setScale(2, RoundingMode.HALF_UP);
			Calendar calendar = Calendar.getInstance();
			calendar.add(Calendar.MINUTE, Math.max(1, validityMinutes));
			Date expirationDate = calendar.getTime();

			MoneyAmountDto insurancePremium = new MoneyAmountDto(monthlyPremium, premiumCurrency.getCurrencyCode());
			MoneyAmountDto policyLimit = new MoneyAmountDto(coverageAmount, premiumCurrency.getCurrencyCode());
			InsuranceQuoteResponseDto response = new InsuranceQuoteResponseDto(RequestStatus.QUOTE_RECEIVED.toString(), expirationDate, insurancePremium, policyLimit);

			// Same path as the underwriter UI (PATCH /insurance-quote-requests/{id}).
			insuranceQuoteRequestProcessingResource.respondToInsuranceQuoteRequest(id, response);
			logger.info("Automatic quote: responded to insurance quote request {}", id);
		} catch (Exception e) {
			logger.error("Automatic quote: failed to respond to insurance quote request {}", id, e);
		}
	}

	private Integer lookUpAge(CustomerInfoEntity customerInfo) {
		if (customerInfo == null || customerInfo.getCustomerId() == null) {
			return null;
		}
		try {
			CustomerDto customer = customerCoreRemoteProxy.getCustomer(customerInfo.getCustomerId());
			if (customer == null || customer.getCustomerProfile() == null || customer.getCustomerProfile().getBirthday() == null) {
				return null;
			}
			LocalDate birthday = customer.getCustomerProfile().getBirthday().toInstant().atZone(ZoneId.systemDefault()).toLocalDate();
			int age = Period.between(birthday, LocalDate.now()).getYears();
			return age > 0 && age < 120 ? age : null;
		} catch (Exception e) {
			logger.debug("Automatic quote: could not look up the age of customer {}: {}", customerInfo.getCustomerId(), e.getMessage());
			return null;
		}
	}

	/** Maps the self-service insurance types (Car/Home/Life/Health Insurance) to the rating products auto/home/life. */
	static String toProduct(String insuranceType) {
		String type = insuranceType == null ? "" : insuranceType.toLowerCase(Locale.ROOT);
		if (type.contains("car") || type.contains("auto") || type.contains("vehicle")) {
			return "auto";
		}
		if (type.contains("home") || type.contains("house") || type.contains("property")) {
			return "home";
		}
		return "life";
	}

	private static BigDecimal defaultCoverage(String product) {
		switch (product) {
		case "auto":
			return BigDecimal.valueOf(100000);
		case "home":
			return BigDecimal.valueOf(500000);
		default:
			return BigDecimal.valueOf(250000);
		}
	}

	/** Fallback premium if the quote-rating-service is unavailable. */
	private static BigDecimal localPremium(String product, BigDecimal coverageAmount, BigDecimal deductible, Integer age) {
		double base;
		double coverageRate;
		switch (product) {
		case "auto":
			base = 60.0;
			coverageRate = 0.0004;
			break;
		case "home":
			base = 25.0;
			coverageRate = 0.00008;
			break;
		default:
			base = 20.0;
			coverageRate = 0.00012;
			break;
		}
		double premium = base + coverageAmount.doubleValue() * coverageRate - deductible.doubleValue() * 0.005;
		if (age != null && age > 50) {
			premium *= 1.0 + (age - 50) * 0.02;
		}
		return BigDecimal.valueOf(Math.max(15.0, premium));
	}

	private static Currency toCurrency(String code, Currency fallback) {
		if (code == null || code.isBlank()) {
			return fallback;
		}
		try {
			return Currency.getInstance(code.trim().toUpperCase(Locale.ROOT));
		} catch (IllegalArgumentException e) {
			return fallback;
		}
	}

	@PreDestroy
	public void shutdown() {
		scheduler.shutdownNow();
	}
}
