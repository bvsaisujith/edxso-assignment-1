from prometheus_client import Counter, Histogram

HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "HTTP requests handled by the API.",
    ["method", "route", "status"],
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
AUTH_FAILURES_TOTAL = Counter(
    "auth_failures_total",
    "Authentication/authorization failures returned by the API.",
    ["reason"],
)
JOBS_CREATED_TOTAL = Counter(
    "jobs_created_total",
    "Jobs accepted by POST /api/generate (excluding idempotent replays).",
)
