package com.lakesidemutual.policymanagement.infrastructure;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

/**
 * Problem pattern {@code policy.slowQuery} (docs/ARCHITECTURE.md section 5.3): when the flag is enabled, every policy
 * read runs a slow database statement ({@code SELECT pg_sleep(?)} on PostgreSQL) so that the response time increases
 * and the statement shows up as a database hotspot. On H2 the delay is simulated with {@code Thread.sleep}.
 */
@Component
public class SlowPolicyQueryProblemPattern {
	public static final String FLAG_KEY = "policy.slowQuery";
	private static final int DEFAULT_DELAY_MS = 1500;

	private final Logger logger = LoggerFactory.getLogger(this.getClass());

	private final FeatureFlagClient featureFlagClient;
	private final JdbcTemplate jdbcTemplate;
	private final boolean postgres;

	public SlowPolicyQueryProblemPattern(FeatureFlagClient featureFlagClient, JdbcTemplate jdbcTemplate,
			@Value("${spring.datasource.url:}") String datasourceUrl) {
		this.featureFlagClient = featureFlagClient;
		this.jdbcTemplate = jdbcTemplate;
		this.postgres = datasourceUrl != null && datasourceUrl.startsWith("jdbc:postgresql:");
	}

	/** Called on policy reads; does nothing unless the flag is enabled. */
	public void apply() {
		if (!featureFlagClient.isEnabled(FLAG_KEY)) {
			return;
		}

		int delayMs = Math.max(0, featureFlagClient.intParam(FLAG_KEY, "delayMs", DEFAULT_DELAY_MS));
		featureFlagClient.recordPatternActive(FLAG_KEY, "slow policy query of " + delayMs + " ms");
		if (postgres) {
			jdbcTemplate.queryForList("SELECT pg_sleep(?)", delayMs / 1000.0d);
		} else {
			try {
				Thread.sleep(delayMs);
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
				logger.debug("Slow query simulation was interrupted");
			}
		}
	}
}
