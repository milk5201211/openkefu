"""Business adapter between WeCom intelligent bots and OpenKefu."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from .. import db
from . import crypto


class WecomError(Exception):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def public_bot(bot: dict) -> dict:
    return {
        "id": bot["id"],
        "name": bot["name"],
        "enabled": bool(bot["enabled"]),
        "auto_reply_enabled": bool(bot["auto_reply_enabled"]),
        "fallback_message": bot["fallback_message"],
        "welcome_message": bot["welcome_message"],
        "token_set": bool(bot["token"]),
        "aes_key_set": bool(bot["aes_key"]),
        "callback_path": f"/api/wecom/callback/{bot['id']}",
        "created_at": bot["created_at"],
        "updated_at": bot["updated_at"],
    }


def validate_secret_fields(values: dict[str, Any], current: dict | None = None) -> None:
    token = values.get("token")
    aes_key = values.get("aes_key")
    if token is not None:
        token = str(token).strip()
        if not 1 <= len(token) <= 64:
            raise WecomError("Token 长度必须为 1–64 个字符")
        if not re.fullmatch(r"[A-Za-z0-9]+", token):
            raise WecomError("Token 只能包含英文字母和数字")
    if aes_key is not None:
        aes_key = str(aes_key).strip()
        if len(aes_key) != 43:
            raise WecomError("Encoding-AESKey 必须为 43 个字符")
        try:
            crypto._key(aes_key)
        except crypto.WecomCryptoError as exc:
            raise WecomError(str(exc)) from exc


def resolve_bot(bot_id: int, timestamp: str, nonce: str, msg_signature: str) -> dict:
    if bot_id:
        bot = db.get_wecom_bot(bot_id)
        if not bot or not bot["enabled"]:
            raise WecomError("机器人不存在或已停用", 403)
        if not crypto.verify_signature(bot["token"], timestamp, nonce, msg_signature):
            raise WecomError("回调签名校验失败", 403)
        return bot

    for bot in db.list_wecom_bots():
        if bot["enabled"] and crypto.verify_signature(
            bot["token"], timestamp, nonce, msg_signature
        ):
            return bot
    raise WecomError("回调签名校验失败", 403)


def _text_content(payload: dict) -> tuple[str, str]:
    msg_type = str(payload.get("msgtype") or "")
    if msg_type == "text":
        return str(payload.get("text", {}).get("content") or ""), "text"
    if msg_type == "voice":
        return str(payload.get("voice", {}).get("content") or ""), "text"
    if msg_type == "mixed":
        items = payload.get("mixed", {}).get("msg_item") or []
        parts = []
        for item in items:
            if item.get("msgtype") == "text":
                parts.append(str(item.get("text", {}).get("content") or ""))
        return "\n".join(parts).strip(), "text"
    if msg_type == "quote":
        quote = payload.get("quote") or {}
        quoted = quote.get("text", {}).get("content") or ""
        current = payload.get("text", {}).get("content") or ""
        return (f"引用：{quoted}\n{current}" if quoted else current).strip(), "text"
    if msg_type == "image":
        return "[图片]", "image"
    if msg_type == "file":
        return f"[文件] {payload.get('file', {}).get('filename') or ''}".strip(), "file"
    if msg_type == "video":
        return "[视频]", "video"
    return f"[{msg_type or '未知'}消息]", "text"


def _strip_bot_mention(text: str) -> str:
    return re.sub(r"^\s*@\S+\s*", "", text, count=1).strip()


def _truncate_utf8(content: str, limit: int = 20480) -> str:
    raw = content.encode("utf-8")
    if len(raw) <= limit:
        return content
    return raw[:limit].decode("utf-8", errors="ignore")


def _stream_reply(bot: dict, msg_id: str, content: str) -> dict:
    digest = hashlib.sha1(f"{bot['id']}:{msg_id}".encode("utf-8")).hexdigest()[:24]
    return {
        "msgtype": "stream",
        "stream": {
            "id": f"openkefu-{digest}",
            "finish": True,
            "content": _truncate_utf8(content),
        },
    }


async def _push_message(message: dict, conversation: dict) -> None:
    # Lazy import avoids a module cycle: main imports this adapter for callbacks.
    from ..main import push_message

    await push_message(message, conversation)


async def _push_conversation(conversation: dict, event: str = "conversation") -> None:
    from ..main import push_conversation

    await push_conversation(conversation, event)


async def _bot_message(
    conversation: dict,
    content: str,
    delivery_status: str = "sent",
) -> dict:
    message = db.add_message(
        conversation["id"],
        "bot",
        content,
        sender_name=db.get_setting("bot_name", "智能助手"),
    )
    db.set_message_delivery(message["id"], delivery_status)
    message = db.q1("SELECT * FROM messages WHERE id = ?", (message["id"],))
    await _push_message(message, db.conversation_detail(conversation["id"]))
    return message


async def process_callback(bot: dict, payload: dict) -> dict | None:
    msg_id = str(payload.get("msgid") or "").strip()
    if not msg_id:
        raise WecomError("回调缺少 msgid")
    existing = db.get_wecom_message(bot["id"], msg_id)
    if existing:
        if existing.get("reply_json"):
            try:
                return json.loads(existing["reply_json"])
            except json.JSONDecodeError:
                return None
        return None

    msg_type = str(payload.get("msgtype") or "")
    if msg_type == "stream":
        stream_id = str(payload.get("stream", {}).get("id") or "")
        row = db.q1(
            "SELECT conversation_id FROM wecom_messages WHERE bot_id = ? AND stream_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (bot["id"], stream_id),
        )
        if row:
            db.create_wecom_message(
                bot["id"], msg_id, row["conversation_id"],
                msg_type="stream", stream_id=stream_id,
            )
        return None

    external_id = str(payload.get("from", {}).get("userid") or "").strip()
    if not external_id:
        raise WecomError("回调缺少发送者标识")
    chat_id = str(payload.get("chatid") or "")
    identity = db.ensure_wecom_identity(bot["id"], external_id, chat_id)
    visitor = db.get_visitor(identity["visitor_id"])
    conversation = db.open_conversation(visitor["id"], f"wecom:{bot['id']}")
    response_url = str(payload.get("response_url") or "")

    event = payload.get("event") or {}
    if msg_type == "event":
        db.create_wecom_message(
            bot["id"], msg_id, conversation["id"],
            chat_id=chat_id, external_id=external_id, msg_type=msg_type,
        )
        if event.get("eventtype") == "enter_chat" and bot["welcome_message"].strip():
            await _bot_message(conversation, bot["welcome_message"].strip())
            await _push_conversation(db.conversation_detail(conversation["id"]), "conversation:new")
            reply = {"msgtype": "text", "text": {"content": bot["welcome_message"].strip()}}
            db.set_wecom_reply(bot["id"], msg_id, json.dumps(reply, ensure_ascii=False))
            return reply
        return None

    content, kind = _text_content(payload)
    record = db.create_wecom_message(
        bot["id"], msg_id, conversation["id"], response_url=response_url,
        chat_id=chat_id, external_id=external_id, msg_type=msg_type,
    )
    if not record:
        return None
    message = db.add_message(
        conversation["id"], "visitor", content,
        sender_id=visitor["id"], sender_name=visitor["name"], kind=kind,
        client_msg_id=msg_id,
    )
    detail = db.conversation_detail(conversation["id"])
    await _push_message(message, detail)

    # Once a human agent owns the conversation, the bot stays silent.
    if conversation["status"] != "queued" or conversation.get("agent_id"):
        return None
    if not bot["auto_reply_enabled"]:
        return None

    match = db.match_auto_reply(_strip_bot_mention(content)) if kind == "text" else None
    reply_text = match["reply"] if match else bot["fallback_message"].strip()
    if not reply_text:
        return None
    await _bot_message(detail, reply_text)
    reply = _stream_reply(bot, msg_id, reply_text)
    db.set_wecom_reply(
        bot["id"], msg_id, json.dumps(reply, ensure_ascii=False), reply["stream"]["id"]
    )
    return reply


def _safe_response_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname == "qyapi.weixin.qq.com"


async def send_stream(bot: dict, response_url: str, stream_id: str, content: str) -> None:
    if not _safe_response_url(response_url):
        raise WecomError("企业微信回复地址无效")
    payload = {
        "msgtype": "stream",
        "stream": {"id": stream_id, "finish": True, "content": _truncate_utf8(content)},
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(response_url, json=payload)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise WecomError("企业微信回复响应格式无效")
            if data.get("errcode") not in (0, None):
                raise WecomError(f"企业微信回复失败：{data.get('errmsg') or data.get('errcode')}")
    except WecomError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise WecomError(f"企业微信回复请求失败：{exc}") from exc


async def deliver_agent_message(message: dict, conversation: dict) -> dict:
    source = str(conversation.get("source") or "")
    if not source.startswith("wecom:"):
        return message
    try:
        bot = db.get_wecom_bot(int(source.split(":", 1)[1]))
        if not bot or not bot["enabled"]:
            raise WecomError("对应企业微信机器人已停用")
        if message["kind"] != "text":
            raise WecomError("企业微信渠道暂仅支持转发文本消息")
        response_url = db.latest_wecom_response_url(conversation["id"])
        if not response_url:
            raise WecomError("缺少有效的企业微信回复上下文，请等待访客再次 @机器人")
        stream_id = f"openkefu-agent-{message['id']}"
        await send_stream(bot, response_url, stream_id, message["content"])
        db.set_message_delivery(message["id"], "sent")
    except WecomError as exc:
        db.set_message_delivery(message["id"], "failed", exc.detail)
    refreshed = db.q1("SELECT * FROM messages WHERE id = ?", (message["id"],))
    return refreshed or message
