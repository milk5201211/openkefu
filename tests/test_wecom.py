"""Enterprise WeChat intelligent-bot channel tests."""

from __future__ import annotations

import base64
import json
import os
import tempfile

os.environ.setdefault("KEFU_DATA_DIR", tempfile.mkdtemp(prefix="openkefu-wecom-test-"))
os.environ.setdefault("KEFU_QUIET", "1")

import pytest
from fastapi.testclient import TestClient

from app import db, wecom


@pytest.fixture(scope="module")
def client():
    with TestClient(wecom_bot_app()) as test_client:
        yield test_client


def wecom_bot_app():
    from app.main import app
    return app


@pytest.fixture(scope="module")
def admin_token(client):
    response = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert response.status_code == 200
    return response.json()["token"]


@pytest.fixture(scope="module")
def bot(client, admin_token):
    aes_key = base64.b64encode(os.urandom(32)).decode().rstrip("=")
    response = client.post(
        "/api/admin/wecom/bots",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "name": "测试群机器人",
            "token": "token123456",
            "aes_key": aes_key,
            "fallback_message": "已收到，正在为您转接人工客服。",
            "welcome_message": "您好，欢迎咨询。",
        },
    )
    assert response.status_code == 200, response.text
    return {"id": response.json()["bot"]["id"], "token": "token123456", "aes_key": aes_key}


def signed_params(bot, timestamp="1700000000", nonce="nonce123"):
    return {
        "msg_signature": wecom.crypto.signature(bot["token"], timestamp, nonce),
        "timestamp": timestamp,
        "nonce": nonce,
    }


def encrypted_callback(bot, payload):
    return {"encrypt": wecom.crypto.encrypt(json.dumps(payload, ensure_ascii=False), bot["aes_key"])}


def text_payload(msg_id, content, user="zhangsan", chat="chat-group-1"):
    return {
        "msgid": msg_id,
        "aibotid": "aibot-test",
        "chatid": chat,
        "chattype": "group",
        "from": {"userid": user},
        "response_url": "https://qyapi.weixin.qq.com/cgi-bin/aibot/response?response_code=test",
        "msgtype": "text",
        "text": {"content": content},
    }


def test_bot_configuration_is_masked(client, admin_token, bot):
    response = client.get("/api/admin/wecom/bots", headers={"Authorization": f"Bearer {admin_token}"})
    assert response.status_code == 200
    row = next(item for item in response.json()["bots"] if item["id"] == bot["id"])
    assert row["token_set"] is True
    assert row["aes_key_set"] is True
    assert "token" not in row and "aes_key" not in row


def test_verify_url(client, bot):
    timestamp, nonce = "1700000001", "nonce456"
    params = signed_params(bot, timestamp, nonce)
    params["echostr"] = wecom.crypto.encrypt("verify-ok", bot["aes_key"])
    response = client.get(f"/api/wecom/callback/{bot['id']}", params=params)
    assert response.status_code == 200, response.text
    assert response.text == "verify-ok"


def test_group_message_auto_reply_and_dedup(client, bot):
    old_assign = db.get_setting("auto_assign", "1")
    db.set_setting("auto_assign", "0")
    try:
        payload = text_payload("wecom-msg-1", "@机器人 请问发票怎么开")
        params = signed_params(bot)
        response = client.post(
            f"/api/wecom/callback/{bot['id']}", params=params,
            json=encrypted_callback(bot, payload),
        )
        assert response.status_code == 200, response.text
        envelope = response.json()
        assert envelope["msg_signature"] == params["msg_signature"]
        reply = wecom.crypto.decrypt_json(envelope["encrypt"], bot["aes_key"])
        assert reply["msgtype"] == "stream"
        assert reply["stream"]["finish"] is True
        assert "发票" in reply["stream"]["content"]

        duplicate = client.post(
            f"/api/wecom/callback/{bot['id']}", params=params,
            json=encrypted_callback(bot, payload),
        )
        assert duplicate.status_code == 200
        duplicate_reply = wecom.crypto.decrypt_json(duplicate.json()["encrypt"], bot["aes_key"])
        assert duplicate_reply == reply

        conversation = db.q1("SELECT * FROM conversations WHERE source = ? ORDER BY id DESC LIMIT 1", (f"wecom:{bot['id']}",))
        assert conversation is not None
        messages = db.list_messages(conversation["id"])
        assert [m["sender_type"] for m in messages] == ["visitor", "bot"]
        assert messages[0]["client_msg_id"] == "wecom-msg-1"
        assert messages[1]["delivery_status"] == "sent"

        refresh_payload = {
            "msgid": "wecom-stream-refresh-1",
            "aibotid": "aibot-test",
            "chatid": "chat-group-1",
            "chattype": "group",
            "from": {"userid": "zhangsan"},
            "msgtype": "stream",
            "stream": {"id": reply["stream"]["id"]},
        }
        refreshed = client.post(
            f"/api/wecom/callback/{bot['id']}", params=signed_params(bot),
            json=encrypted_callback(bot, refresh_payload),
        )
        assert refreshed.status_code == 200
        assert refreshed.content == b""
        assert db.get_wecom_message(bot["id"], "wecom-stream-refresh-1") is not None
    finally:
        db.set_setting("auto_assign", old_assign)


def test_fallback_and_bad_signature(client, bot):
    old_assign = db.get_setting("auto_assign", "1")
    db.set_setting("auto_assign", "0")
    try:
        payload = text_payload("wecom-msg-2", "这是一个没有配置关键词的问题", user="lisi", chat="chat-group-2")
        response = client.post(
            f"/api/wecom/callback/{bot['id']}", params=signed_params(bot),
            json=encrypted_callback(bot, payload),
        )
        assert response.status_code == 200, response.text
        reply = wecom.crypto.decrypt_json(response.json()["encrypt"], bot["aes_key"])
        assert reply["stream"]["content"] == "已收到，正在为您转接人工客服。"
    finally:
        db.set_setting("auto_assign", old_assign)

    denied = client.post(
        f"/api/wecom/callback/{bot['id']}",
        params={"msg_signature": "bad", "timestamp": "1", "nonce": "2"},
        json=encrypted_callback(bot, payload),
    )
    assert denied.status_code == 403


def test_agent_reply_delivery_and_retry(client, bot, admin_token, monkeypatch):
    conversation = db.q1(
        "SELECT * FROM conversations WHERE source = ? ORDER BY id DESC LIMIT 1",
        (f"wecom:{bot['id']}",),
    )
    assert conversation is not None
    headers = {"Authorization": f"Bearer {admin_token}"}
    accepted = client.post(f"/api/conversations/{conversation['id']}/accept", headers=headers)
    assert accepted.status_code == 200

    captured = {}

    async def fake_send(bot_row, response_url, stream_id, content):
        captured.update({"url": response_url, "stream_id": stream_id, "content": content})

    monkeypatch.setattr(wecom.service, "send_stream", fake_send)
    sent = client.post(
        f"/api/conversations/{conversation['id']}/messages",
        headers=headers,
        json={"content": "人工客服为您解答", "client_msg_id": "agent-wecom-1"},
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["message"]["delivery_status"] == "sent"
    assert captured["content"] == "人工客服为您解答"

    async def failed_send(*args, **kwargs):
        raise wecom.service.WecomError("模拟网络失败")

    monkeypatch.setattr(wecom.service, "send_stream", failed_send)
    failed = client.post(
        f"/api/conversations/{conversation['id']}/messages",
        headers=headers,
        json={"content": "这条消息将失败", "client_msg_id": "agent-wecom-2"},
    )
    assert failed.json()["message"]["delivery_status"] == "failed"

    monkeypatch.setattr(wecom.service, "send_stream", fake_send)
    retried = client.post(
        f"/api/conversations/{conversation['id']}/messages/{failed.json()['message']['id']}/retry",
        headers=headers,
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["message"]["delivery_status"] == "sent"


def test_enter_chat_welcome(client, bot):
    payload = {
        "msgid": "wecom-event-1",
        "aibotid": "aibot-test",
        "chattype": "single",
        "from": {"userid": "wangwu"},
        "msgtype": "event",
        "event": {"eventtype": "enter_chat"},
    }
    response = client.post(
        f"/api/wecom/callback/{bot['id']}", params=signed_params(bot),
        json=encrypted_callback(bot, payload),
    )
    assert response.status_code == 200, response.text
    reply = wecom.crypto.decrypt_json(response.json()["encrypt"], bot["aes_key"])
    assert reply == {"msgtype": "text", "text": {"content": "您好，欢迎咨询。"}}
