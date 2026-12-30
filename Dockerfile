FROM python:3.13-slim AS base
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY slipway slipway

FROM base AS api
USER 10001
CMD ["uvicorn", "slipway.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

# The only image that is ever given the Docker socket.
FROM base AS worker
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:29-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
COPY samples samples
CMD ["python", "-m", "slipway.worker"]
