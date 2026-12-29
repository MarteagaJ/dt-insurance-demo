# syntax=docker/dockerfile:1
# Always-on API traffic for the Lakeside Mutual Dynatrace demo (web UI on 8089, test autostarts).
FROM locustio/locust:2.32.4
ENV PYTHONUNBUFFERED=1 \
    TARGET_BASE_URL=http://web-gateway:8000 \
    LOAD_SHAPE=diurnal \
    MIN_USERS=5 \
    MAX_USERS=25
COPY --chown=locust:locust locustfile.py demo_users.py /home/locust/
WORKDIR /home/locust
USER locust
EXPOSE 8089
# The base image's ENTRYPOINT is "locust". --autostart starts the test right away and keeps the web UI.
# No --run-time: the LoadTestShape never ends, so the test runs until the container stops.
CMD ["-f", "/home/locust/locustfile.py", "--autostart", "--web-host", "0.0.0.0", "--web-port", "8089", "--loglevel", "INFO"]
