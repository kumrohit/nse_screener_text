"""Local-only web server: Host allow-list and cross-site write refusal."""
from __future__ import annotations

from fastapi.testclient import TestClient

from screener import config, webapp

SPEC = {"conditions": [{"type": "compare", "left": "close", "op": ">", "right": "ema_50"}]}


def client(host="127.0.0.1:8601"):
    return TestClient(webapp.app, base_url=f"http://{host}")


def test_host_allow_list(monkeypatch):
    monkeypatch.setattr(config, "ALLOWED_HOSTS", ["127.0.0.1", "localhost", "::1"])
    assert client().get("/api/v2/status").status_code == 200
    assert client("localhost:8601").get("/api/v2/status").status_code == 200
    assert client("[::1]:8601").get("/api/v2/status").status_code == 200
    r = client("evil.example:8601").get("/api/v2/status")
    assert r.status_code == 421
    assert client("127.0.0.1.evil.example").get("/app/").status_code == 421


def test_cross_site_writes_refused_same_origin_allowed():
    c = client()
    url = "/api/v2/screens/validate"
    assert c.post(url, json={"spec": SPEC}).status_code == 200                    # curl / scripts
    assert c.post(url, json={"spec": SPEC}, headers={
        "Origin": "http://127.0.0.1:8601", "Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert c.post(url, json={"spec": SPEC}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post(url, json={"spec": SPEC}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post(url, json={"spec": SPEC}, headers={"Origin": "null"}).status_code == 403
    assert c.post(url, json={"spec": SPEC}, headers={"Origin": "http://localhost:8601"}).status_code == 403
    # reads stay open to the same checks only by Host
    assert c.get("/api/v2/status", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200
