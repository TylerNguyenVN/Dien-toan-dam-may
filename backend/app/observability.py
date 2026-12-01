import json
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

_REDACTED_KEYS = {
    "password",
    "token",
    "secret",
    "authorization",
    "connection_string",
    "sas",
    "sig",
    "key",
    "raw_payload",
    "api_key",
    "x-api-key",
}

_DASHBOARD_PATH_RE = re.compile(r"^/api/v1/datasets/[^/]+/dashboard$")


def _sanitize_value(key: str, val: Any) -> Any:
    lowered = key.lower()
    if any(r in lowered for r in _REDACTED_KEYS):
        return "[REDACTED]"
    if isinstance(val, dict):
        return {k: _sanitize_value(str(k), v) for k, v in val.items()}
    if isinstance(val, str) and ("sig=" in val or "SharedAccessSignature" in val or "AccountKey=" in val):
        return "[REDACTED_CREDENTIAL_OR_SAS]"
    return val


def log_event(level: str, event: str, **fields: Any) -> None:
    """Emit single-line structured JSON log to stdout without credentials or private content."""
    payload: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": level.upper(),
        "event": event,
    }
    for k, v in fields.items():
        if v is not None:
            payload[k] = _sanitize_value(k, v)
    print(json.dumps(payload, default=str), flush=True)


class LatencyTracker:
    """Thread-safe bounded ring buffer tracking request latencies in milliseconds."""

    def __init__(self, max_samples: int = 1000):
        self._samples: deque[float] = deque(maxlen=max_samples)
        self._lock = threading.Lock()

    def record(self, ms: float) -> None:
        with self._lock:
            self._samples.append(float(ms))

    def p95(self) -> float:
        with self._lock:
            if not self._samples:
                return 0.0
            ordered = sorted(self._samples)
        idx = min(int(len(ordered) * 0.95), len(ordered) - 1)
        return round(ordered[idx], 2)


dashboard_latency_tracker = LatencyTracker(max_samples=1000)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attaches X-Request-ID, records dashboard p95 latency, and emits structured HTTP logs."""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id
        t0 = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        response.headers["X-Request-ID"] = request_id

        path = request.url.path
        if _DASHBOARD_PATH_RE.match(path) and response.status_code < 500:
            dashboard_latency_tracker.record(duration_ms)

        if path != "/health":
            log_event(
                "INFO",
                "HTTP_REQUEST",
                request_id=request_id,
                method=request.method,
                path=path,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
        return response
