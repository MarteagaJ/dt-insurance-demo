package com.lakesidemutual.customerselfservice.logging;

import java.util.Locale;

import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.filter.Filter;
import ch.qos.logback.core.spi.FilterReply;

/**
 * Logback filter that lets an appender through only if it matches the LOG_FORMAT environment variable.
 * logback-spring.xml attaches a plain-text and a JSON console appender; with LOG_FORMAT=json only the JSON appender
 * writes, otherwise (unset, "text", anything else) only the plain-text appender writes.
 */
public class LogFormatFilter extends Filter<ILoggingEvent> {
	private String format = "text";
	private boolean active = true;

	/** The format of the appender this filter is attached to: "json" or "text". */
	public void setFormat(String format) {
		this.format = format;
	}

	@Override
	public void start() {
		String configured = System.getenv("LOG_FORMAT");
		if (configured == null || configured.isBlank()) {
			configured = System.getProperty("LOG_FORMAT", "text");
		}
		boolean jsonWanted = "json".equals(configured.trim().toLowerCase(Locale.ROOT));
		boolean jsonAppender = "json".equalsIgnoreCase(format == null ? "" : format.trim());
		active = jsonAppender == jsonWanted;
		super.start();
	}

	@Override
	public FilterReply decide(ILoggingEvent event) {
		return active ? FilterReply.NEUTRAL : FilterReply.DENY;
	}
}
