package com.lakesidemutual.customerselfservice.interfaces.configuration;

import java.time.Duration;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.web.client.RestTemplateBuilder;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Profile;
import org.springframework.web.client.RestTemplate;

/**
 * Provides a RestTemplate that can be injected into other components. The
 * RestTemplate uses the configured API Key when making a request.
 *
 * The RestTemplate is created with Spring's RestTemplateBuilder (so that tracing instrumentation applies) and is
 * active in every profile except "test" (previously only in "default", which broke the "postgres" profile).
 */
@Configuration
@Profile("!test")
public class DefaultAuthenticatedRestTemplateClient {
	@Autowired
	private HeaderRequestInterceptor headerRequestInterceptor;

	@Bean
	public RestTemplate restTemplate(RestTemplateBuilder restTemplateBuilder) {
		return restTemplateBuilder
				.setConnectTimeout(Duration.ofSeconds(5))
				.setReadTimeout(Duration.ofSeconds(30))
				.additionalInterceptors(headerRequestInterceptor)
				.build();
	}
}
