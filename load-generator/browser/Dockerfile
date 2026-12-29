# syntax=docker/dockerfile:1
# Real-browser sessions for Dynatrace RUM. The base image ships Chromium and its system dependencies.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TARGET_BASE_URL=http://web-gateway:8000 \
    AGENT_CONSOLE_URL=http://web-gateway:8001 \
    BROWSER_CONCURRENCY=2 \
    BROWSER_PAUSE_SECONDS=5 \
    BROWSER_HEADLESS=true
WORKDIR /app
COPY requirements.txt .
RUN pip install --break-system-packages -r requirements.txt
COPY demo_users.py browser_traffic.py ./
# pwuser is the non-root user provided by the Playwright image (browsers live in /ms-playwright).
USER pwuser
CMD ["python", "/app/browser_traffic.py"]
