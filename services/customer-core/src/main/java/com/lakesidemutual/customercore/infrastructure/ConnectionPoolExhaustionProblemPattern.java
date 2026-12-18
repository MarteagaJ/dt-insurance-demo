package com.lakesidemutual.customercore.infrastructure;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

import javax.sql.DataSource;

import jakarta.annotation.PreDestroy;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

/**
 * Problem pattern {@code customercore.connectionPoolExhaustion} (docs/ARCHITECTURE.md section 5.3): when the flag is
 * enabled, every customer read checks out a raw JDBC connection from the pool and holds it for {@code holdMs}
 * milliseconds before it is released by a background task. Under concurrent load the (small) Hikari pool drains,
 * requests wait for a connection until the pool's connection timeout expires and then fail.
 */
@Component
public class ConnectionPoolExhaustionProblemPattern {
	public static final String FLAG_KEY = "customercore.connectionPoolExhaustion";
	private static final int DEFAULT_HOLD_MS = 10000;

	private final Logger logger = LoggerFactory.getLogger(this.getClass());

	private final FeatureFlagClient featureFlagClient;
	private final DataSource dataSource;
	private final ScheduledExecutorService releaser = Executors.newScheduledThreadPool(1, runnable -> {
		Thread thread = new Thread(runnable, "connection-releaser");
		thread.setDaemon(true);
		return thread;
	});

	public ConnectionPoolExhaustionProblemPattern(FeatureFlagClient featureFlagClient, DataSource dataSource) {
		this.featureFlagClient = featureFlagClient;
		this.dataSource = dataSource;
	}

	/**
	 * Called on customer reads; does nothing unless the flag is enabled.
	 *
	 * @throws IllegalStateException if no connection can be obtained from the pool (the request then fails)
	 */
	public void apply() {
		if (!featureFlagClient.isEnabled(FLAG_KEY)) {
			return;
		}

		int holdMs = Math.max(0, featureFlagClient.intParam(FLAG_KEY, "holdMs", DEFAULT_HOLD_MS));
		featureFlagClient.recordPatternActive(FLAG_KEY, "holding a database connection for " + holdMs + " ms");

		final Connection connection;
		try {
			connection = dataSource.getConnection();
		} catch (SQLException e) {
			logger.error("Could not obtain a database connection from the pool: {}", e.getMessage());
			throw new IllegalStateException("Database connection pool exhausted", e);
		}

		try {
			releaser.schedule(() -> close(connection), holdMs, TimeUnit.MILLISECONDS);
		} catch (RejectedExecutionException e) {
			close(connection);
		}
	}

	private void close(Connection connection) {
		try {
			connection.close();
		} catch (SQLException e) {
			logger.warn("Failed to release a held database connection: {}", e.getMessage());
		}
	}

	@PreDestroy
	public void shutdown() {
		releaser.shutdown();
	}
}
