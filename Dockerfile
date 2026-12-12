FROM python:3.12.16-slim

# Run as a non-root user: if the process is ever compromised, it can't
# touch the rest of the container.
RUN useradd --create-home --uid 10001 pulsewatch
WORKDIR /app

# Dependencies first, from the lock file: this layer is cached until the
# lock changes, so code-only changes rebuild in seconds.
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY pyproject.toml ./
COPY pulsewatch ./pulsewatch
RUN pip install --no-cache-dir --no-deps .

RUN mkdir /data && chown pulsewatch /data
USER pulsewatch
VOLUME ["/data"]
EXPOSE 8080

# Docker marks the container unhealthy if /healthz stops answering 200.
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz').status==200 else 1)"

CMD ["pulsewatch", "--config", "/config/config.toml", "--log-format", "json"]
