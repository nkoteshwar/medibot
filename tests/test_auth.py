"""Roles may only come from a valid login token."""
import sys
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import main
from guardrail_pipeline.service import GuardedResult


@pytest.fixture
def client(monkeypatch):
    def fake_guarded(question, role):
        return GuardedResult(request_id="r1", decision="allowed", response={"answer": role, "sources": []})
    monkeypatch.setattr(main, "run_guarded", fake_guarded)
    monkeypatch.setattr(main, "build_vector_store", lambda **_: None)
    return TestClient(main.app)


def login(client, username):
    token = client.post("/login", json={"username": username, "password": "medibot123"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("path", ["/chat", "/admin/reindex"])
def test_login_is_required(client, path):
    body = {"question": "hi", "role": "admin"}
    assert client.post(path, json=body).status_code == 401
    forged = jwt.encode({"role": "admin"}, "wrong-secret-wrong-secret-wrong-secret", algorithm="HS256")
    assert client.post(path, json=body, headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_role_comes_from_the_token_not_the_body(client):
    r = client.post("/chat", json={"question": "hi", "role": "admin"}, headers=login(client, "nurse.priya"))
    assert (r.status_code, r.json()["role"], r.json()["answer"]) == (200, "nurse", "nurse")


def test_only_admin_can_reindex(client):
    assert client.post("/admin/reindex", headers=login(client, "nurse.priya")).status_code == 403
    assert client.post("/admin/reindex", headers=login(client, "admin.sys")).status_code == 200
