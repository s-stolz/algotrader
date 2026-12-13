# syntax=docker/dockerfile:1.20
FROM python:3.15.2-slim
WORKDIR /workspace
COPY constraints-shared.txt ./
COPY scripts/python_environment.py ./scripts/python_environment.py
COPY --parents libs/*/pyproject.toml live-trading-service/pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python scripts/python_environment.py install live-trading-service --third-party-only
COPY libs ./libs
COPY live-trading-service ./live-trading-service
RUN python scripts/python_environment.py install live-trading-service
WORKDIR /workspace/live-trading-service
CMD ["sh", "-c", "exec uvicorn live_trading.main:configured_app --factory --host 0.0.0.0 --port ${LIVE_TRADING_PORT}"]
