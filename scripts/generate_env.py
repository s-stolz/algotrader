#!/usr/bin/env python3
"""Generate config env files from tracked topology and local secrets."""

from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "PyYAML is required for scripts/generate_env.py. "
        "Install it with: python -m pip install pyyaml"
    ) from exc


ROOT_DIR = Path(__file__).resolve().parent.parent
TOPOLOGY_PATH = ROOT_DIR / "config" / "topology.yaml"
LOCAL_TOPOLOGY_PATH = ROOT_DIR / "config" / "topology.local.yaml"
SECRETS_PATH = ROOT_DIR / "config" / ".env.secrets.local"
OUTPUT_SHARED_PATH = ROOT_DIR / "config" / ".env.shared"
OUTPUT_DB_SECRETS_PATH = ROOT_DIR / "config" / ".env.secrets.db"
OUTPUT_RUNTIME_SECRETS_PATH = ROOT_DIR / "config" / ".env.secrets.runtime"
OUTPUT_BROKER_SECRETS_PATH = ROOT_DIR / "config" / ".env.secrets.broker"
REQUIRED_SECRETS = (
    "TIMESCALEDB_PASSWORD",
    "CTRADER_CLIENT_ID",
    "CTRADER_SECRET",
    "CTRADER_ACCESS_TOKEN",
    "CTRADER_REFRESH_TOKEN",
    "CTRADER_HOST_TYPE",
    "ACCOUNT_ID",
)
DOCKER_RESOURCE_PATHS = {
    "database_accessor_api": "services.database_accessor_api.resources",
    "indicator_api": "services.indicator_api.resources",
    "backtester_api": "services.backtester.api.resources",
    "live_trading_service": "services.live_trading.resources",
    "broker_service": "services.broker_service.resources",
    "realtime_service": "services.realtime_service.resources",
    "frontend": "services.frontend.resources",
    "backtester_worker": "services.backtester.worker.resources",
    "ingestion_service": "services.ingestion_service.resources",
    "redis": "infrastructure.redis.resources",
    "timescaledb": "infrastructure.timescaledb.resources",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Generate config/.env.shared, config/.env.secrets.db, "
            "config/.env.secrets.runtime, and config/.env.secrets.broker "
            "from config/topology.yaml, optional config/topology.local.yaml, "
            "and config/.env.secrets.local"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite existing .env file",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="validate inputs and print missing keys without writing .env",
    )
    return parser.parse_args()


def read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ValueError(f"Missing topology file: {path}")
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file)
    if not isinstance(data, dict):
        raise ValueError("Topology root must be a mapping")
    return data


def load_topology(
    path: Path = TOPOLOGY_PATH,
    local_path: Path = LOCAL_TOPOLOGY_PATH,
) -> dict[str, Any]:
    """Load shared defaults and optional partial machine overrides."""
    topology = read_yaml(path)
    if local_path.exists():
        merge_topology(topology, read_yaml(local_path))
    return topology


def merge_topology(topology: dict[str, Any], overrides: dict[str, Any], prefix: str = "") -> None:
    """Merge known fields recursively, preserving explicit null overrides."""
    for key, value in overrides.items():
        field = f"{prefix}.{key}" if prefix else key
        if field == "services.realtime_service.network.health.published_port":
            continue  # Legacy overrides cannot publish the internal health endpoint.
        if key not in topology:
            raise ValueError(f"Unknown local topology key: {field}")
        if isinstance(topology[key], dict):
            if not isinstance(value, dict):
                raise ValueError(f"{field} must be a mapping")
            merge_topology(topology[key], value, field)
        else:
            if isinstance(value, (dict, list)):
                raise ValueError(f"{field} must be a scalar value")
            topology[key] = value


def build_history_env(topology: dict[str, Any]) -> dict[str, str]:
    """Validate the mutually exclusive ingestion history options."""
    days = required(topology, "services.ingestion_service.history.lookback_days")
    start = required(topology, "services.ingestion_service.history.start_date")
    if (days is None) == (start is None):
        raise ValueError("Ingestion history requires exactly one of lookback_days or start_date")
    if days is not None:
        if type(days) is not int or days <= 0:
            raise ValueError("history.lookback_days must be a positive integer")
        try:
            datetime.now(timezone.utc) - timedelta(days=days)
        except OverflowError as exc:
            raise ValueError("history.lookback_days exceeds the supported date range") from exc
    if start is not None:
        if not isinstance(start, str):
            raise ValueError("history.start_date must be a quoted YYYY-MM-DD string")
        try:
            parsed = date.fromisoformat(start)
        except ValueError as exc:
            raise ValueError("history.start_date must use YYYY-MM-DD") from exc
        if parsed.isoformat() != start or parsed > datetime.now(timezone.utc).date():
            raise ValueError("history.start_date must use YYYY-MM-DD and cannot be in the future")
    return {
        "INGESTION_HISTORY_LOOKBACK_DAYS": stringify(days),
        "INGESTION_HISTORY_START_DATE": stringify(start),
    }


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"Invalid env line in {path}: {raw_line}")
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def required(topology: dict[str, Any], path: str) -> Any:
    current: Any = topology
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise ValueError(f"Missing topology key: {path}")
        current = current[part]
    return current


def stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def build_docker_resource_env(topology: dict[str, Any]) -> dict[str, str]:
    env: dict[str, str] = {}
    for service, path in DOCKER_RESOURCE_PATHS.items():
        cpus = required(topology, f"{path}.cpus")
        memory_mb = required(topology, f"{path}.memory_reservation_mb")
        if type(cpus) not in (int, float) or not math.isfinite(cpus) or cpus <= 0:
            raise ValueError(f"{path}.cpus must be a finite positive number")
        if type(memory_mb) is not int or memory_mb <= 0:
            raise ValueError(f"{path}.memory_reservation_mb must be a positive integer")
        prefix = f"COMPOSE_{service.upper()}"
        env[f"{prefix}_CPUS"] = stringify(cpus)
        env[f"{prefix}_MEMORY_RESERVATION"] = f"{memory_mb}m"
    return env


def validate_network_ports(topology: dict[str, Any]) -> None:
    published: dict[int, str] = {}
    networks = (
        "services.database_accessor_api.network",
        "services.indicator_api.network",
        "services.backtester.api.network",
        "services.live_trading.network",
        "services.broker_service.network",
        "services.ingestion_service.network",
        "services.realtime_service.network.websocket",
        "services.frontend.network",
        "infrastructure.redis.network",
        "infrastructure.timescaledb.network",
    )
    for path in (*networks, "services.realtime_service.network.health"):
        fields = ("port", "published_port") if path in networks else ("port",)
        for field in fields:
            value = required(topology, f"{path}.{field}")
            if type(value) is not int or not 1 <= value <= 65535:
                raise ValueError(f"{path}.{field} must be an integer from 1 to 65535")
            if field == "published_port" and required(topology, "mode") == "development":
                if value in published:
                    raise ValueError(
                        f"Duplicate published port {value}: {published[value]} and {path}"
                    )
                published[value] = path
    realtime = required(topology, "services.realtime_service.network")
    if realtime["websocket"]["port"] == realtime["health"]["port"]:
        raise ValueError("Realtime WebSocket and health ports must differ within their container")


def build_env(
    topology: dict[str, Any],
    secrets: dict[str, str],
) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    validate_network_ports(topology)
    history_env = build_history_env(topology)
    mode = required(topology, "mode")
    public_host = required(topology, "public.host")

    db_api_host = required(topology, "services.database_accessor_api.network.host")
    db_api_port = required(topology, "services.database_accessor_api.network.port")
    db_api_published_port = required(
        topology, "services.database_accessor_api.network.published_port"
    )
    db_api_log_level = required(topology, "services.database_accessor_api.logging.level")
    db_api_log_format = required(topology, "services.database_accessor_api.logging.format")

    indicator_host = required(topology, "services.indicator_api.network.host")
    indicator_port = required(topology, "services.indicator_api.network.port")
    indicator_published_port = required(topology, "services.indicator_api.network.published_port")
    indicator_log_level = required(topology, "services.indicator_api.logging.level")
    indicator_log_format = required(topology, "services.indicator_api.logging.format")

    backtester_host = required(topology, "services.backtester.api.network.host")
    backtester_port = required(topology, "services.backtester.api.network.port")
    backtester_published_port = required(topology, "services.backtester.api.network.published_port")
    backtester_log_level = required(topology, "services.backtester.logging.level")
    backtester_log_format = required(topology, "services.backtester.logging.format")

    live_host = required(topology, "services.live_trading.network.host")
    live_port = required(topology, "services.live_trading.network.port")
    broker_host = required(topology, "services.broker_service.network.host")
    broker_port = required(topology, "services.broker_service.network.port")
    broker_published_port = required(topology, "services.broker_service.network.published_port")
    broker_log_level = required(topology, "services.broker_service.logging.level")
    broker_log_format = required(topology, "services.broker_service.logging.format")

    realtime_service_ws_port = required(
        topology, "services.realtime_service.network.websocket.port"
    )
    realtime_service_ws_published_port = required(
        topology, "services.realtime_service.network.websocket.published_port"
    )
    realtime_service_health_port = required(
        topology, "services.realtime_service.network.health.port"
    )
    realtime_service_log_level = required(topology, "services.realtime_service.logging.level")
    realtime_service_log_format = required(topology, "services.realtime_service.logging.format")

    frontend_port = required(topology, "services.frontend.network.port")
    frontend_published_port = required(topology, "services.frontend.network.published_port")

    redis_host = required(topology, "infrastructure.redis.network.host")
    redis_port = required(topology, "infrastructure.redis.network.port")
    redis_published_port = required(topology, "infrastructure.redis.network.published_port")
    redis_db = required(topology, "infrastructure.redis.database")

    timescaledb_host = required(topology, "infrastructure.timescaledb.network.host")
    timescaledb_port = required(topology, "infrastructure.timescaledb.network.port")
    timescaledb_published_port = required(
        topology, "infrastructure.timescaledb.network.published_port"
    )
    timescaledb_user = required(topology, "infrastructure.timescaledb.database.user")
    timescaledb_db = required(topology, "infrastructure.timescaledb.database.name")
    timescaledb_echo = required(topology, "infrastructure.timescaledb.database.echo")

    realtime_service_redis_block_ms = required(
        topology, "services.realtime_service.consumer.block_ms"
    )
    realtime_service_redis_batch_size = required(
        topology, "services.realtime_service.consumer.batch_size"
    )

    ingestion_host = required(topology, "services.ingestion_service.network.host")
    ingestion_port = required(topology, "services.ingestion_service.network.port")
    ingestion_published_port = required(
        topology, "services.ingestion_service.network.published_port"
    )

    ingestion_log_level = required(topology, "services.ingestion_service.logging.level")
    ingestion_log_format = required(topology, "services.ingestion_service.logging.format")
    ingestion_batch_size = required(topology, "services.ingestion_service.consumer.batch_size")
    ingestion_block_ms = required(topology, "services.ingestion_service.consumer.block_ms")

    backtester_worker_heartbeat_interval = required(
        topology,
        "services.backtester.worker.heartbeat.interval_seconds",
    )
    backtester_worker_stale_after = required(
        topology,
        "services.backtester.worker.heartbeat.stale_after_seconds",
    )
    backtester_max_backtest_candidate_count = required(
        topology,
        "services.backtester.backtests.max_candidate_count",
    )

    broker_redis_stream_db = required(topology, "services.broker_service.streams.redis_db")
    broker_tick_queue_size = required(topology, "services.broker_service.streams.ticks.queue_size")
    broker_tick_stream_maxlen = required(
        topology, "services.broker_service.streams.ticks.max_length"
    )
    broker_candle_stream_maxlen = required(
        topology, "services.broker_service.streams.candles.max_length"
    )
    account_stream_maxlen = required(
        topology, "services.broker_service.streams.accounts.max_length"
    )
    workspace_stream_maxlen = required(
        topology, "services.live_trading.streams.workspace.max_length"
    )
    broker_max_symbol_streams = required(
        topology, "services.broker_service.streams.limits.max_symbol_streams"
    )
    broker_max_trendbar_streams = required(
        topology, "services.broker_service.streams.limits.max_trendbar_streams"
    )
    broker_request_timeout = required(
        topology, "services.broker_service.ctrader.request_timeout_seconds"
    )

    redis_url = f"redis://{redis_host}:{redis_port}/{redis_db}"
    broker_redis_url = f"redis://{redis_host}:{redis_port}/{broker_redis_stream_db}"

    shared_env = {
        "MODE": stringify(mode),
        "PUBLIC_HOST": stringify(public_host),
        "DATABASE_ACCESSOR_API_BASE_URL": f"http://{db_api_host}:{db_api_port}",
        "DATABASE_ACCESSOR_HOST": stringify(db_api_host),
        "DATABASE_ACCESSOR_PORT": stringify(db_api_port),
        "DATABASE_ACCESSOR_PUBLISHED_PORT": stringify(db_api_published_port),
        "DATABASE_ACCESSOR_LOG_LEVEL": stringify(db_api_log_level),
        "DATABASE_ACCESSOR_LOG_FORMAT": stringify(db_api_log_format),
        "INDICATOR_API_HOST": stringify(indicator_host),
        "INDICATOR_API_PORT": stringify(indicator_port),
        "INDICATOR_API_PUBLISHED_PORT": stringify(indicator_published_port),
        "INDICATOR_API_BASE_URL": f"http://{indicator_host}:{indicator_port}",
        "INDICATOR_API_LOG_LEVEL": stringify(indicator_log_level),
        "INDICATOR_API_LOG_FORMAT": stringify(indicator_log_format),
        "BACKTESTER_API_HOST": stringify(backtester_host),
        "BACKTESTER_API_PORT": stringify(backtester_port),
        "BACKTESTER_API_PUBLISHED_PORT": stringify(backtester_published_port),
        "BACKTESTER_LOG_LEVEL": stringify(backtester_log_level),
        "BACKTESTER_LOG_FORMAT": stringify(backtester_log_format),
        "BACKTESTER_WORKER_HEARTBEAT_INTERVAL_SECONDS": stringify(
            backtester_worker_heartbeat_interval
        ),
        "BACKTESTER_WORKER_STALE_AFTER_SECONDS": stringify(backtester_worker_stale_after),
        "BACKTESTER_MAX_BACKTEST_CANDIDATE_COUNT": stringify(
            backtester_max_backtest_candidate_count
        ),
        "LIVE_TRADING_HOST": stringify(live_host),
        "LIVE_TRADING_PORT": stringify(live_port),
        "LIVE_TRADING_PUBLISHED_PORT": stringify(
            required(topology, "services.live_trading.network.published_port")
        ),
        "VITE_PROXY_LIVE_TARGET": f"http://{live_host}:{live_port}",
        "BROKER_SERVICE_HOST": stringify(broker_host),
        "BROKER_SERVICE_PORT": stringify(broker_port),
        "BROKER_SERVICE_PUBLISHED_PORT": stringify(broker_published_port),
        "BROKER_SERVICE_BASE_URL": f"http://{broker_host}:{broker_port}",
        "BROKER_LOG_LEVEL": stringify(broker_log_level),
        "BROKER_LOG_FORMAT": stringify(broker_log_format),
        "REALTIME_SERVICE_WS_PORT": stringify(realtime_service_ws_port),
        "REALTIME_SERVICE_WS_PUBLISHED_PORT": stringify(realtime_service_ws_published_port),
        "REALTIME_SERVICE_HEALTH_PORT": stringify(realtime_service_health_port),
        "REALTIME_SERVICE_LOG_LEVEL": stringify(realtime_service_log_level),
        "REALTIME_SERVICE_LOG_FORMAT": stringify(realtime_service_log_format),
        "FRONTEND_PORT": stringify(frontend_port),
        "FRONTEND_PUBLISHED_PORT": stringify(frontend_published_port),
        "REDIS_HOST": stringify(redis_host),
        "REDIS_PORT": stringify(redis_port),
        "REDIS_PUBLISHED_PORT": stringify(redis_published_port),
        "REDIS_URL": redis_url,
        "TIMESCALEDB_HOST": stringify(timescaledb_host),
        "TIMESCALEDB_PORT": stringify(timescaledb_port),
        "TIMESCALEDB_PUBLISHED_PORT": stringify(timescaledb_published_port),
        "TIMESCALEDB_USER": stringify(timescaledb_user),
        "TIMESCALEDB_DB": stringify(timescaledb_db),
        "TIMESCALEDB_ECHO": stringify(timescaledb_echo),
        "POSTGRES_USER": stringify(timescaledb_user),
        "POSTGRES_DB": stringify(timescaledb_db),
        "VITE_PROXY_DATA_ACCESSOR_TARGET": f"http://{db_api_host}:{db_api_port}",
        "VITE_PROXY_BACKTESTER_TARGET": f"http://{backtester_host}:{backtester_port}",
        "VITE_PROXY_BROKER_TARGET": f"http://{broker_host}:{broker_port}",
        "VITE_PROXY_INGESTION_TARGET": f"http://{ingestion_host}:{ingestion_port}",
        "INGESTION_API_HOST": stringify(ingestion_host),
        "INGESTION_API_PORT": stringify(ingestion_port),
        "INGESTION_API_PUBLISHED_PORT": stringify(ingestion_published_port),
        "VITE_PROXY_INDICATOR_TARGET": f"http://{indicator_host}:{indicator_port}",
        "VITE_WS_URL": f"ws://{public_host}:{realtime_service_ws_published_port}",
        **history_env,
        "INGESTION_LOG_LEVEL": stringify(ingestion_log_level),
        "INGESTION_LOG_FORMAT": stringify(ingestion_log_format),
        "CONSUMER_BATCH_SIZE": stringify(ingestion_batch_size),
        "CONSUMER_BLOCK_MS": stringify(ingestion_block_ms),
        "REALTIME_SERVICE_REDIS_BLOCK_MS": stringify(realtime_service_redis_block_ms),
        "REALTIME_SERVICE_REDIS_BATCH_SIZE": stringify(realtime_service_redis_batch_size),
        "BROKER_REDIS_URL": broker_redis_url,
        "BROKER_TOKEN_REDIS_KEY": "broker:auth:ctrader:current",
        "BROKER_TOKEN_REFRESH_EARLY_SECONDS": "604800",
        "BROKER_TOKEN_REFRESH_RETRY_DELAY_SECONDS": "30",
        "BROKER_TOKEN_REFRESH_MAX_RETRIES": "3",
        "BROKER_TICK_QUEUE_SIZE": stringify(broker_tick_queue_size),
        "BROKER_TICK_STREAM_MAXLEN": stringify(broker_tick_stream_maxlen),
        "BROKER_CANDLE_STREAM_MAXLEN": stringify(broker_candle_stream_maxlen),
        "BROKER_ACCOUNT_STREAM_MAXLEN": stringify(account_stream_maxlen),
        "WORKSPACE_STREAM_MAXLEN": stringify(workspace_stream_maxlen),
        "BROKER_MAX_SYMBOL_STREAMS": stringify(broker_max_symbol_streams),
        "BROKER_MAX_TRENDBAR_STREAMS": stringify(broker_max_trendbar_streams),
        "BROKER_CTRADER_REQUEST_TIMEOUT_SECONDS": stringify(broker_request_timeout),
        "CTRADER_TOKEN_URL": "https://openapi.ctrader.com/apps/token",
        "CTRADER_ACCESS_TOKEN_EXPIRES_IN_SECONDS": "2628000",
        "CTRADER_TOKEN_REQUEST_TIMEOUT_SECONDS": "10.0",
    }

    shared_env.update(build_docker_resource_env(topology))

    db_secrets_env: dict[str, str] = {}
    runtime_secrets_env = {
        "ACCOUNT_ID": secrets.get("ACCOUNT_ID", ""),
        "CTRADER_HOST_TYPE": secrets.get("CTRADER_HOST_TYPE", ""),
    }
    if additional := secrets.get("CTRADER_ADDITIONAL_ACCOUNTS"):
        routes = {key: grant["CTRADER_HOST_TYPE"] for key, grant in json.loads(additional).items()}
        if any(not key.isdecimal() or host not in ("demo", "live") for key, host in routes.items()):
            raise ValueError("Invalid cTrader account route")
        runtime_secrets_env["BROKER_ADDITIONAL_ROUTES"] = json.dumps(routes, separators=(",", ":"))
    broker_secrets_env = {
        "CTRADER_CLIENT_ID": secrets.get("CTRADER_CLIENT_ID", ""),
        "CTRADER_SECRET": secrets.get("CTRADER_SECRET", ""),
        "CTRADER_ACCESS_TOKEN": secrets.get("CTRADER_ACCESS_TOKEN", ""),
        "CTRADER_REFRESH_TOKEN": secrets.get("CTRADER_REFRESH_TOKEN", ""),
        "CTRADER_HOST_TYPE": secrets.get("CTRADER_HOST_TYPE", ""),
    }

    for key in (
        "CTRADER_ACCESS_TOKEN_ISSUED_AT",
        "CTRADER_ACCESS_TOKEN_EXPIRES_AT",
        "CTRADER_ADDITIONAL_ACCOUNTS",
    ):
        if secrets.get(key):
            broker_secrets_env[key] = secrets[key]

    timescaledb_password = secrets.get("TIMESCALEDB_PASSWORD", "")
    db_secrets_env["TIMESCALEDB_PASSWORD"] = timescaledb_password
    db_secrets_env["POSTGRES_PASSWORD"] = timescaledb_password
    return shared_env, db_secrets_env, runtime_secrets_env, broker_secrets_env


def validate(
    db_secrets_env: dict[str, str],
    runtime_secrets_env: dict[str, str],
    broker_secrets_env: dict[str, str],
) -> list[str]:
    merged = {**db_secrets_env, **runtime_secrets_env, **broker_secrets_env}
    missing = [key for key in REQUIRED_SECRETS if not merged.get(key)]
    if not db_secrets_env.get("TIMESCALEDB_PASSWORD"):
        missing.append("TIMESCALEDB_PASSWORD")
    return missing


def format_env(env: dict[str, str]) -> str:
    lines = [
        "# GENERATED FILE - DO NOT EDIT",
        "# Source: config/topology.yaml + config/.env.secrets.local",
    ]
    for key in sorted(env.keys()):
        if key in {"BROKER_TICK_STREAM_MAXLEN", "BROKER_CANDLE_STREAM_MAXLEN"} and env[key] == "":
            continue
        lines.append(f"{key}={env[key]}")
    lines.append("")
    return "\n".join(lines)


def write_output(path: Path, content: str) -> bool:
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing == content:
            return False
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    return True


def main() -> int:
    args = parse_args()
    topology = load_topology()
    secrets = read_env(SECRETS_PATH)
    shared_env, db_secrets_env, runtime_secrets_env, broker_secrets_env = build_env(
        topology,
        secrets,
    )
    missing = validate(db_secrets_env, runtime_secrets_env, broker_secrets_env)

    if missing:
        print("Missing required secret values:")
        for key in missing:
            print(f"  - {key}")
        return 1

    if args.validate:
        print("Configuration is valid.")
        return 0

    if not args.force and (
        OUTPUT_SHARED_PATH.exists()
        or OUTPUT_DB_SECRETS_PATH.exists()
        or OUTPUT_RUNTIME_SECRETS_PATH.exists()
        or OUTPUT_BROKER_SECRETS_PATH.exists()
    ):
        print(
            f"{OUTPUT_SHARED_PATH}, {OUTPUT_DB_SECRETS_PATH}, "
            f"{OUTPUT_RUNTIME_SECRETS_PATH}, or "
            f"{OUTPUT_BROKER_SECRETS_PATH} already exists. "
            "Use --force to overwrite."
        )
        return 1

    outputs = (
        (OUTPUT_SHARED_PATH, format_env(shared_env)),
        (OUTPUT_DB_SECRETS_PATH, format_env(db_secrets_env)),
        (OUTPUT_RUNTIME_SECRETS_PATH, format_env(runtime_secrets_env)),
        (OUTPUT_BROKER_SECRETS_PATH, format_env(broker_secrets_env)),
    )
    for path, content in outputs:
        if write_output(path, content):
            print(f"Wrote {path}")
        else:
            print(f"Unchanged {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
