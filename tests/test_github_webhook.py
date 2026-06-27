from __future__ import annotations

import hashlib
import hmac

from fastapi.testclient import TestClient

import app.api.github_webhook as github_webhook_module
from app.main import app


def _signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_github_webhook_verifies_signature(monkeypatch) -> None:
    secret = "webhook-secret"
    body = b'{"action":"opened"}'

    monkeypatch.setattr(github_webhook_module.settings, "github_webhook_secret", secret)
    monkeypatch.setattr(
        github_webhook_module.graph,
        "invoke",
        lambda state: {"result": None, "skip_pipeline": True, "summary": "Skipped triage."},
    )

    client = TestClient(app)
    response = client.post(
        "/webhook/github",
        data=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _signature(secret, body),
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_github_webhook_rejects_invalid_signature(monkeypatch) -> None:
    monkeypatch.setattr(
        github_webhook_module.settings,
        "github_webhook_secret",
        "webhook-secret",
    )

    client = TestClient(app)
    response = client.post(
        "/webhook/github",
        data=b'{"action":"opened"}',
        headers={
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": "sha256=bad",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid GitHub webhook signature"
