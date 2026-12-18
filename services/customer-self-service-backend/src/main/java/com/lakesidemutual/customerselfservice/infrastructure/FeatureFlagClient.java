package com.lakesidemutual.customerselfservice.infrastructure;

import java.time.Duration;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.web.client.RestTemplateBuilder;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestTemplate;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import io.opentelemetry.api.trace.Span;

/**
 * FeatureFlagClient polls the feature-flag-service ({@code GET {FLAG_SERVICE_URL}/api/flags}) in the background
 * and caches the flags in memory (see docs/ARCHITECTURE.md section 5.2).
 *
 * The client fails open: if the flag service cannot be reached, every flag is treated as disabled.
 */
@Component
public class FeatureFlagClient {
	private static final Logger logger = LoggerFactory.getLogger(FeatureFlagClient.class);

	private static final class FlagState {
		private final boolean enabled;
		private final JsonNode params;

		private FlagState(boolean enabled, JsonNode params) {
			this.enabled = enabled;
			this.params = params;
		}

		private String paramsJson() {
			return params == null || params.isNull() || params.isMissingNode() ? "{}" : params.toString();
		}

		private boolean sameAs(FlagState other) {
			return other != null && enabled == other.enabled && paramsJson().equals(other.paramsJson());
		}
	}

	private final Map<String, FlagState> flags = new ConcurrentHashMap<>();
	private final RestTemplate restTemplate;
	private final ObjectMapper objectMapper = new ObjectMapper();
	private final String flagsUrl;
	private volatile boolean flagServiceReachable = true;

	public FeatureFlagClient(RestTemplateBuilder restTemplateBuilder, @Value("${featureflags.serviceUrl}") String flagServiceUrl) {
		this.restTemplate = restTemplateBuilder
				.setConnectTimeout(Duration.ofSeconds(2))
				.setReadTimeout(Duration.ofSeconds(3))
				.build();
		String baseUrl = flagServiceUrl == null ? "" : flagServiceUrl.trim();
		while (baseUrl.endsWith("/")) {
			baseUrl = baseUrl.substring(0, baseUrl.length() - 1);
		}
		this.flagsUrl = baseUrl + "/api/flags";
	}

	@Scheduled(fixedDelayString = "${featureflags.pollIntervalSeconds:5}", initialDelayString = "1", timeUnit = java.util.concurrent.TimeUnit.SECONDS)
	public void poll() {
		JsonNode root;
		try {
			String body = restTemplate.getForObject(flagsUrl, String.class);
			root = body == null ? null : objectMapper.readTree(body);
		} catch (Exception e) {
			if (flagServiceReachable) {
				logger.warn("Feature flag service at {} is not reachable ({}); treating all flags as disabled", flagsUrl, e.getMessage());
				flagServiceReachable = false;
			}
			disableAll();
			return;
		}

		if (!flagServiceReachable) {
			logger.info("Feature flag service at {} is reachable again", flagsUrl);
			flagServiceReachable = true;
		}

		JsonNode flagList = root == null ? null : root.get("flags");
		if (flagList == null || !flagList.isArray()) {
			return;
		}

		Set<String> seen = new HashSet<>();
		for (JsonNode flag : flagList) {
			JsonNode keyNode = flag.get("key");
			if (keyNode == null || !keyNode.isTextual()) {
				continue;
			}
			String key = keyNode.asText();
			seen.add(key);
			JsonNode enabledNode = flag.get("enabled");
			boolean enabled = enabledNode != null && enabledNode.asBoolean(false);
			update(key, new FlagState(enabled, flag.get("params")));
		}

		for (String key : flags.keySet()) {
			if (!seen.contains(key)) {
				update(key, new FlagState(false, null));
			}
		}
	}

	private void disableAll() {
		for (Map.Entry<String, FlagState> entry : flags.entrySet()) {
			update(entry.getKey(), new FlagState(false, entry.getValue().params));
		}
	}

	private void update(String key, FlagState newState) {
		FlagState oldState = flags.put(key, newState);
		boolean changed = oldState == null ? newState.enabled : !newState.sameAs(oldState);
		if (changed) {
			logger.info("feature flag {} changed: enabled={} params={}", key, newState.enabled, newState.paramsJson());
		}
	}

	/** Returns true if the flag is known and enabled. Unknown flags and an unreachable flag service mean "disabled". */
	public boolean isEnabled(String key) {
		FlagState state = flags.get(key);
		return state != null && state.enabled;
	}

	/** Returns the integer parameter {@code name} of the flag {@code key}, or {@code defaultValue} if it is missing or invalid. */
	public int intParam(String key, String name, int defaultValue) {
		FlagState state = flags.get(key);
		if (state == null || state.params == null || !state.params.isObject()) {
			return defaultValue;
		}
		JsonNode value = state.params.get(name);
		if (value == null || value.isNull()) {
			return defaultValue;
		}
		if (value.isNumber()) {
			return value.asInt(defaultValue);
		}
		if (value.isTextual()) {
			try {
				return (int) Double.parseDouble(value.asText().trim());
			} catch (NumberFormatException e) {
				return defaultValue;
			}
		}
		return defaultValue;
	}

	/**
	 * Marks the current request as affected by a problem pattern: adds the span attribute
	 * {@code feature_flag.key} (picked up by OneAgent and the OTel agent) and logs a WARN line.
	 */
	public void recordPatternActive(String key, String detail) {
		Span.current().setAttribute("feature_flag.key", key);
		logger.warn("problem pattern {} active: {}", key, detail);
	}
}
