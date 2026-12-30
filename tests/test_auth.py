"""Authentication and token tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.db import get_admin_pool
from app.queueing import redis_connection

pytestmark = pytest.mark.integration


def test_register_login_me_and_duplicate_email(client, register_user):
    user = register_user()

    duplicate = client.post(
        "/api/auth/register", json={"email": user["email"], "password": "another-password-123"}
    )
    assert duplicate.status_code == 409

    me = client.get("/api/me", headers=user["headers"])
    assert me.status_code == 200
    body = me.json()
    assert body["user"]["email"] == user["email"]
    assert body["wallet"] == {"balance": 100, "reserved": 0, "available": 100}
    assert body["job_cost"] == 10

    # Email is case-insensitive and normalised.
    login = client.post(
        "/api/auth/login",
        json={"email": user["email"].upper(), "password": user["password"]},
    )
    assert login.status_code == 200
    assert login.json()["token_type"] == "bearer"
    assert login.json()["expires_in"] == 15 * 60
    assert login.json()["user"]["id"] == user["user"]["id"]


def test_bad_credentials_are_rejected(client, register_user):
    user = register_user()
    wrong = client.post(
        "/api/auth/login", json={"email": user["email"], "password": "wrong-password"}
    )
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "Invalid email or password"

    unknown = client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"}
    )
    assert unknown.status_code == 401
    assert unknown.json()["detail"] == "Invalid email or password"


def test_protected_routes_require_valid_token(client, register_user):
    user = register_user()
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/jobs").status_code == 401

    bad = client.get("/api/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert bad.status_code == 401
    assert bad.headers["WWW-Authenticate"] == "Bearer"

    # Tampered payload / wrong signature.
    token = user["token"]
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload}.{'A' * len(signature)}"
    assert client.get("/api/me", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401


def test_expired_token_is_rejected(client, register_user, settings):
    user = register_user()
    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": user["user"]["id"],
            "role": "user",
            "iat": now - timedelta(minutes=30),
            "exp": now - timedelta(minutes=1),
            "iss": "edxso",
            "jti": "expired-test",
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    response = client.get("/api/me", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401

    # A token signed with a different secret is rejected too.
    forged = jwt.encode(
        {
            "sub": user["user"]["id"],
            "role": "admin",
            "iat": now,
            "exp": now + timedelta(minutes=15),
            "iss": "edxso",
            "jti": "forged-test",
        },
        "a-completely-different-secret-key-of-sufficient-length",
        algorithm="HS256",
    )
    assert client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_deleted_user_token_is_rejected(client, register_user):
    user = register_user()
    with get_admin_pool().connection() as conn:
        with conn.transaction():
            conn.execute("DELETE FROM users WHERE id = %s", (user["user"]["id"],))
    assert client.get("/api/me", headers=user["headers"]).status_code == 401


def test_metrics_exposes_security_and_http_counters(client, register_user):
    user = register_user()
    client.get("/api/me", headers={"Authorization": "Bearer invalid"})
    client.get("/api/me", headers=user["headers"])
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    text = metrics.text
    assert "http_requests_total" in text
    assert "auth_failures_total" in text
    assert "http_request_duration_seconds" in text
