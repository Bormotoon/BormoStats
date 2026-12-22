"""Dependency helpers.

The ClickHouse client is owned by the application lifespan (see ``app.main``):
it is created on startup, stored on ``app.state`` and closed on shutdown. A lazy
fallback keeps tooling that instantiates the app without lifespan working.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Annotated, Any

import clickhouse_connect
import structlog
from app.core.config import Settings, get_settings
from app.db.ch import build_pool_manager, build_raw_client
from app.models.admin import AdminRequestContext
from app.services.query_cache import QueryCache
from fastapi import Depends, FastAPI, Request
from prometheus_client import Counter, Histogram
from redis import Redis

LOGGER = structlog.get_logger(__name__)

CLICKHOUSE_QUERY_SECONDS = Histogram(
    "backend_clickhouse_query_duration_seconds",
    "Latency of ClickHouse calls issued by the backend",
    ["operation"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
CLICKHOUSE_QUERY_ERRORS = Counter(
    "backend_clickhouse_query_errors_total",
    "ClickHouse calls issued by the backend that raised an error",
    ["operation"],
)

_CLIENT_LOCK = threading.Lock()
_QUERY_CACHE_LOCK = threading.Lock()
_REDIS_LOCK = threading.Lock()


def get_app_settings() -> Settings:
    return get_settings()


def _instrument(client: clickhouse_connect.driver.Client) -> clickhouse_connect.driver.Client:
    for operation in ("query", "command", "insert"):
        original = getattr(client, operation)

        def timed(
            *args: Any, _original: Any = original, _op: str = operation, **kwargs: Any
        ) -> Any:
            started = time.perf_counter()
            try:
                return _original(*args, **kwargs)
            except Exception:
                CLICKHOUSE_QUERY_ERRORS.labels(operation=_op).inc()
                raise
            finally:
                CLICKHOUSE_QUERY_SECONDS.labels(operation=_op).observe(
                    time.perf_counter() - started
                )

        setattr(client, operation, timed)
    return client


class ThreadLocalChClient:
    """Thread-safe ClickHouse client facade backed by per-thread Client instances.

    ``clickhouse_connect.driver.Client`` is not thread-safe (concurrent calls share
    mutable state). This wrapper allocates one instrumented ``Client`` per thread
    sharing a single ``urllib3.PoolManager`` owned by the facade.
    """

    def __init__(
        self,
        factory: Callable[[Any], clickhouse_connect.driver.Client],
        *,
        pool_mgr: Any = None,
    ) -> None:
        self._factory = factory
        self._pool_mgr = pool_mgr
        self._local = threading.local()
        self._lock = threading.Lock()
        self._clients: list[clickhouse_connect.driver.Client] = []
        self._closed = False

    def _get(self) -> clickhouse_connect.driver.Client:
        client: clickhouse_connect.driver.Client | None = getattr(self._local, "client", None)
        if client is None:
            with self._lock:
                if self._closed:
                    raise RuntimeError("ClickHouse client pool is closed")
                client = self._factory(self._pool_mgr)
                self._clients.append(client)
            self._local.client = client
        return client

    def query(self, *args: Any, **kwargs: Any) -> Any:
        return self._get().query(*args, **kwargs)

    def command(self, *args: Any, **kwargs: Any) -> Any:
        return self._get().command(*args, **kwargs)

    def insert(self, *args: Any, **kwargs: Any) -> Any:
        return self._get().insert(*args, **kwargs)

    def ping(self) -> Any:
        return self._get().ping()

    def raw_query(self, *args: Any, **kwargs: Any) -> Any:
        return self._get().raw_query(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            clients = list(self._clients)
            self._clients.clear()
            pool_mgr = self._pool_mgr
            self._pool_mgr = None
        for client in clients:
            try:
                client.close()
            except Exception as exc:
                LOGGER.warning("clickhouse_thread_client_close_failed", error=str(exc))
        if pool_mgr is not None:
            try:
                pool_mgr.clear()
            except Exception as exc:
                LOGGER.warning("clickhouse_pool_clear_failed", error=str(exc))


def create_ch_client(
    settings: Settings,
    *,
    pool_mgr: Any = None,
) -> clickhouse_connect.driver.Client:
    kwargs: dict[str, Any] = {
        "host": settings.ch_host,
        "port": settings.ch_port,
        "username": settings.ch_user,
        "password": settings.ch_password,
        "database": settings.ch_db,
        "pool_maxsize": settings.ch_pool_maxsize,
        "connect_timeout": settings.ch_connect_timeout_seconds,
        "query_timeout": settings.ch_query_timeout_seconds,
    }
    if pool_mgr is not None:
        kwargs["pool_mgr"] = pool_mgr
    return _instrument(build_raw_client(**kwargs))


def open_ch_client(app: FastAPI, settings: Settings) -> clickhouse_connect.driver.Client:
    with _CLIENT_LOCK:
        client: clickhouse_connect.driver.Client | None = getattr(app.state, "ch_client", None)
        if client is None:
            pool_maxsize = getattr(settings, "ch_pool_maxsize", 16)
            pool_mgr = build_pool_manager(pool_maxsize)
            wrapper = ThreadLocalChClient(
                lambda pm: create_ch_client(settings, pool_mgr=pm),
                pool_mgr=pool_mgr,
            )
            app.state.ch_client = wrapper
            return wrapper
        return client


def close_ch_client(app: FastAPI) -> None:
    with _CLIENT_LOCK:
        client: clickhouse_connect.driver.Client | None = getattr(app.state, "ch_client", None)
        app.state.ch_client = None
    if client is not None:
        try:
            client.close()
        except Exception as exc:
            LOGGER.warning("clickhouse_client_close_failed", error=str(exc))


def get_ch_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> clickhouse_connect.driver.Client:
    return open_ch_client(request.app, settings)


def open_query_cache(app: FastAPI, settings: Settings) -> QueryCache | None:
    """Shared analytics query cache, or ``None`` when ``QUERY_CACHE_TTL_SECONDS`` is 0."""
    if settings.query_cache_ttl_seconds <= 0:
        return None
    with _QUERY_CACHE_LOCK:
        cache: QueryCache | None = getattr(app.state, "query_cache", None)
        if cache is None:
            cache = QueryCache.from_url(
                settings.authenticated_redis_url,
                ttl_seconds=settings.query_cache_ttl_seconds,
                max_entry_bytes=settings.query_cache_max_entry_bytes,
            )
            app.state.query_cache = cache
        return cache


def close_query_cache(app: FastAPI) -> None:
    with _QUERY_CACHE_LOCK:
        cache: QueryCache | None = getattr(app.state, "query_cache", None)
        app.state.query_cache = None
    if cache is not None:
        try:
            cache.close()
        except Exception as exc:
            LOGGER.warning("query_cache_close_failed", error=str(exc))


def get_query_cache(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> QueryCache | None:
    return open_query_cache(request.app, settings)


def open_redis_client(app: FastAPI, settings: Settings) -> Redis:
    with _REDIS_LOCK:
        client: Redis | None = getattr(app.state, "redis_client", None)
        if client is None:
            client = Redis.from_url(
                settings.authenticated_redis_url,
                socket_timeout=2,
                socket_connect_timeout=2,
            )
            app.state.redis_client = client
        return client


def close_redis_client(app: FastAPI) -> None:
    with _REDIS_LOCK:
        client: Redis | None = getattr(app.state, "redis_client", None)
        app.state.redis_client = None
    if client is not None:
        try:
            client.close()
        except Exception as exc:
            LOGGER.warning("redis_client_close_failed", error=str(exc))


def get_admin_request_context(request: Request) -> AdminRequestContext:
    client_host = request.client.host if request.client is not None else "unknown"
    return AdminRequestContext(
        path=request.url.path,
        method=request.method,
        remote_addr=client_host,
        forwarded_for=request.headers.get("X-Forwarded-For"),
        user_agent=request.headers.get("User-Agent"),
        request_id=getattr(request.state, "request_id", None),
    )


ChClientDependency = Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)]
SettingsDependency = Annotated[Settings, Depends(get_app_settings)]
QueryCacheDependency = Annotated[QueryCache | None, Depends(get_query_cache)]
AdminRequestContextDependency = Annotated[
    AdminRequestContext,
    Depends(get_admin_request_context),
]
