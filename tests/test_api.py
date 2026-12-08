"""API tests. Each run uses a throw-away data directory, so tests are isolated."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("KEFU_DATA_DIR", tempfile.mkdtemp(prefix="openkefu-test-"))
os.environ.setdefault("KEFU_QUIET", "1")

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app import db


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def agent_token(client):
    res = client.post("/api/auth/login", json={"username": "kefu01", "password": "kefu123"})
    assert res.status_code == 200, res.text
    return res.json()["token"]


@pytest.fixture(scope="module")
def admin_token(client):
    res = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert res.status_code == 200, res.text
    return res.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_health(client):
    assert client.get("/healthz").json()["status"] == "ok"


def test_login_rejects_wrong_password(client):
    res = client.post("/api/auth/login", json={"username": "kefu01", "password": "nope"})
    assert res.status_code == 401


def test_requires_token(client):
    assert client.get("/api/conversations").status_code == 401


def test_visitor_flow(client, agent_token):
    # Nobody online yet → the conversation queues and the bot answers keywords.
    client.patch("/api/agents/me", json={"status": "offline"}, headers=auth(agent_token))

    session = client.post("/api/visitor/session", json={"referer": "https://example.com"})
    assert session.status_code == 200
    v_token = session.json()["token"]
    conv_id = session.json()["conversation"]["id"]
    assert session.json()["conversation"]["status"] == "queued"

    sent = client.post(
        "/api/visitor/message",
        json={"token": v_token, "content": "你好，请问价格", "client_msg_id": "m1"},
    )
    assert sent.status_code == 200

    state = client.get("/api/visitor/state", params={"token": v_token}).json()
    senders = [m["sender_type"] for m in state["messages"]]
    assert "bot" in senders, "keyword auto reply should fire"
    assert "system" in senders, "offline notice should be queued"

    # Duplicate client_msg_id must not create a second row.
    client.post("/api/visitor/message",
                json={"token": v_token, "content": "你好，请问价格", "client_msg_id": "m1"})
    state = client.get("/api/visitor/state", params={"token": v_token}).json()
    assert len([m for m in state["messages"] if m["client_msg_id"] == "m1"]) == 1

    # Agent comes online, picks the conversation up and replies.
    client.patch("/api/agents/me", json={"status": "online"}, headers=auth(agent_token))
    accepted = client.post(f"/api/conversations/{conv_id}/accept", headers=auth(agent_token))
    assert accepted.status_code == 200
    assert accepted.json()["conversation"]["status"] == "active"

    reply = client.post(
        f"/api/conversations/{conv_id}/messages",
        json={"content": "您好，2 核 4G 起步", "client_msg_id": "a1"},
        headers=auth(agent_token),
    )
    assert reply.status_code == 200

    state = client.get("/api/visitor/state", params={"token": v_token}).json()
    assert state["conversation"]["unread_visitor"] == 0
    assert any(m["sender_type"] == "agent" for m in state["messages"])


def test_close_and_rate(client, agent_token):
    conv = client.get("/api/conversations", headers=auth(agent_token)).json()["conversations"][0]
    conv_id = conv["id"]
    client.post(f"/api/conversations/{conv_id}/close", headers=auth(agent_token))

    detail = client.get(f"/api/conversations/{conv_id}", headers=auth(agent_token)).json()
    visitor = db.q1("SELECT token FROM visitors WHERE id = ?", (detail["conversation"]["visitor_id"],))
    res = client.post("/api/visitor/rating",
                      json={"token": visitor["token"], "score": 4, "comment": "不错"})
    assert res.status_code == 200
    assert res.json()["conversation"]["rating"] == 4


def test_agent_management(client, admin_token, agent_token):
    created = client.post(
        "/api/agents",
        json={"username": "seat_x", "password": "secret123", "display_name": "测试坐席"},
        headers=auth(admin_token),
    )
    assert created.status_code == 200
    seat_id = created.json()["agent"]["id"]

    dup = client.post(
        "/api/agents",
        json={"username": "seat_x", "password": "secret123", "display_name": "重复"},
        headers=auth(admin_token),
    )
    assert dup.status_code == 409

    forbidden = client.post(
        "/api/agents",
        json={"username": "seat_y", "password": "secret123", "display_name": "越权"},
        headers=auth(agent_token),
    )
    assert forbidden.status_code == 403

    assert client.delete(f"/api/agents/{seat_id}", headers=auth(admin_token)).status_code == 200


def test_auto_and_quick_replies(client, admin_token, agent_token):
    rule = client.post(
        "/api/auto-replies",
        json={"keyword": "发票", "reply": "支持专票与普票", "match_type": "contains"},
        headers=auth(admin_token),
    ).json()["auto_reply"]
    assert rule["enabled"] == 1

    patched = client.patch(f"/api/auto-replies/{rule['id']}", json={"enabled": False},
                           headers=auth(admin_token))
    assert patched.json()["auto_reply"]["enabled"] == 0

    quick = client.get("/api/quick-replies", headers=auth(agent_token)).json()
    assert len(quick["quick_replies"]) >= 3


def test_settings_and_stats(client, admin_token):
    res = client.put("/api/settings", json={"settings": {"site_name": "测试站点"}},
                     headers=auth(admin_token))
    assert res.json()["settings"]["site_name"] == "测试站点"

    stats = client.get("/api/stats/overview", headers=auth(admin_token)).json()
    assert stats["today_conversations"] >= 1
    assert len(stats["trend"]) == 7
    assert stats["avg_rating"] > 0


def test_export_csv(client, admin_token):
    res = client.get("/api/conversations/export.csv", headers=auth(admin_token))
    assert res.status_code == 200
    assert res.text.lstrip("\ufeff").splitlines()[0].startswith("会话ID")


def test_upload_rejects_non_image(client, agent_token):
    res = client.post("/api/upload", params={"token": agent_token},
                      content=b"text", headers={"Content-Type": "text/plain"})
    assert res.status_code == 400


def test_reply_requires_ownership(client, admin_token, agent_token):
    created = client.post(
        "/api/agents",
        json={"username": "seat_own", "password": "secret123", "display_name": "坐席 B"},
        headers=auth(admin_token),
    ).json()["agent"]
    other = client.post("/api/auth/login",
                        json={"username": "seat_own", "password": "secret123"}).json()["token"]

    conv_id = db.q1("SELECT id FROM conversations ORDER BY id DESC LIMIT 1")["id"]
    db.execute(
        "UPDATE conversations SET agent_id = (SELECT id FROM agents WHERE username = 'kefu01'),"
        " status = 'active' WHERE id = ?",
        (conv_id,),
    )

    res = client.post(f"/api/conversations/{conv_id}/messages",
                      json={"content": "越权回复"}, headers=auth(other))
    assert res.status_code == 409

    # Admins may step in on any conversation.
    res = client.post(f"/api/conversations/{conv_id}/messages",
                      json={"content": "管理员介入"}, headers=auth(admin_token))
    assert res.status_code == 200

    client.delete(f"/api/agents/{created['id']}", headers=auth(admin_token))


def test_ws_rejects_bad_token(client):
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/agent?token=bad") as ws:
            ws.receive_json()
