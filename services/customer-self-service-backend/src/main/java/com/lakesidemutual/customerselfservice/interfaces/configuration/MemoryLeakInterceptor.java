package com.lakesidemutual.customerselfservice.interfaces.configuration;

import java.util.ArrayList;
import java.util.List;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import com.lakesidemutual.customerselfservice.infrastructure.FeatureFlagClient;

/**
 * Problem pattern {@code selfservice.memoryLeak} (docs/ARCHITECTURE.md section 5.3): while the flag is enabled, every
 * request retains {@code mbPerRequest} MB in a static list. The retained memory is capped at about 1.5 GB, so the heap
 * fills up and the JVM ends in GC thrashing or an OutOfMemoryError (the container image starts the JVM with
 * -XX:+ExitOnOutOfMemoryError, which turns this into a restart). When the flag is disabled the memory is released.
 */
@Component
public class MemoryLeakInterceptor implements HandlerInterceptor {
	public static final String FLAG_KEY = "selfservice.memoryLeak";
	private static final int DEFAULT_MB_PER_REQUEST = 1;
	private static final long MAX_RETAINED_BYTES = 1536L * 1024L * 1024L;
	private static final int ONE_MB = 1024 * 1024;

	/** Intentionally static: this is the "leak". */
	private static final List<byte[]> RETAINED = new ArrayList<>();
	private static long retainedBytes = 0;

	private final Logger logger = LoggerFactory.getLogger(this.getClass());

	@Autowired
	private FeatureFlagClient featureFlagClient;

	@Override
	public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) {
		if (!featureFlagClient.isEnabled(FLAG_KEY)) {
			releaseIfDisabled();
			return true;
		}

		int mbPerRequest = Math.max(0, Math.min(64, featureFlagClient.intParam(FLAG_KEY, "mbPerRequest", DEFAULT_MB_PER_REQUEST)));
		long retainedMb;
		synchronized (RETAINED) {
			for (int i = 0; i < mbPerRequest && retainedBytes + ONE_MB <= MAX_RETAINED_BYTES; i++) {
				byte[] chunk = new byte[ONE_MB];
				// Touch every page so that the memory is really committed.
				for (int offset = 0; offset < chunk.length; offset += 4096) {
					chunk[offset] = 1;
				}
				RETAINED.add(chunk);
				retainedBytes += ONE_MB;
			}
			retainedMb = retainedBytes / ONE_MB;
		}
		featureFlagClient.recordPatternActive(FLAG_KEY, "retaining " + mbPerRequest + " MB per request, " + retainedMb + " MB retained in total");
		return true;
	}

	/** Releases the retained memory once the flag has been switched off (also checked periodically without traffic). */
	@Scheduled(fixedDelay = 5000)
	public void releaseIfDisabled() {
		if (featureFlagClient.isEnabled(FLAG_KEY)) {
			return;
		}
		synchronized (RETAINED) {
			if (RETAINED.isEmpty()) {
				return;
			}
			long releasedMb = retainedBytes / ONE_MB;
			RETAINED.clear();
			retainedBytes = 0;
			logger.info("Problem pattern {} disabled, released {} MB of retained memory", FLAG_KEY, releasedMb);
		}
	}
}
