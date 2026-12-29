# Edge gateway for Lakeside Mutual (docs/ARCHITECTURE.md §2).
# Listens on 8000-8003 (unprivileged ports), so it runs as the non-root
# "nginx" user (uid 101).
FROM nginx:1.27-alpine

# Contract defaults (compose/k8s service names). Override any of them at runtime.
ENV UPSTREAM_SELF_SERVICE_FRONTEND=customer-self-service-frontend:80 \
    UPSTREAM_CUSTOMER_MANAGEMENT_FRONTEND=customer-management-frontend:80 \
    UPSTREAM_POLICY_MANAGEMENT_FRONTEND=policy-management-frontend:80 \
    UPSTREAM_SELF_SERVICE=customer-self-service-backend:8080 \
    UPSTREAM_POLICY=policy-management-backend:8090 \
    UPSTREAM_CUSTOMER_MANAGEMENT=customer-management-backend:8100 \
    UPSTREAM_QUOTES=quote-rating-service:8210 \
    UPSTREAM_CLAIMS=claims-service:8220 \
    UPSTREAM_BILLING=billing-service:8240 \
    UPSTREAM_FLAGS=feature-flag-service:8200 \
    UPSTREAM_LOCUST=load-generator:8089 \
    NGINX_RESOLVER="" \
    NGINX_UPSTREAM_DOMAIN_SUFFIX=auto \
    PROXY_TIMEOUT=60s \
    DT_RUM_SNIPPET=""

COPY nginx.conf /etc/nginx/nginx.conf
COPY snippets/ /etc/nginx/snippets/
COPY templates/ /etc/nginx/templates/
COPY docker-entrypoint.d/05-gateway-env.envsh /docker-entrypoint.d/05-gateway-env.envsh

RUN rm -f /etc/nginx/conf.d/default.conf \
 && mkdir -p /etc/nginx/rum \
 && chmod 0755 /docker-entrypoint.d/05-gateway-env.envsh \
 && chown -R 101:101 /etc/nginx/conf.d /etc/nginx/rum /var/cache/nginx

USER 101
EXPOSE 8000 8001 8002 8003
