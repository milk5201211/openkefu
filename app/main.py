"""OpenKefu HTTP + WebSocket API."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import mimetypes
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, config, db, ratelimit, wecom
from .hub import hub

WEB_DIR = config.BASE_DIR / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    app.state.secret = auth.load_secret()
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def _quiet_disconnect(loop_: asyncio.AbstractEventLoop, context: dict) -> None:
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        if previous is not None:
            previous(loop_, context)
        else:
            loop_.default_exception_handler(context)

    # 浏览器关页、网络抖动导致的连接重置属于正常现象，不应刷成错误堆栈。
    loop.set_exception_handler(_quiet_disconnect)
    try:
        yield
    finally:
        loop.set_exception_handler(previous)


app = FastAPI(title="OpenKefu", version="1.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=False,
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def public_agent(row: dict) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "status": row["status"],
        "color": row["color"],
    }


def public_config() -> dict:
    settings = db.all_settings()
    in_hours = db.within_work_hours(settings.get("work_hours", ""))
    # 与自动分配口径一致：以坐席状态为准，而不是当前 WebSocket 连接数
    online_agents = db.q1(
        "SELECT COUNT(*) AS n FROM agents WHERE status IN ('online','busy')"
    )["n"] > 0
    return {
        "site_name": settings.get("site_name", "OpenKefu"),
        "welcome_message": settings.get("welcome_message", ""),
        "offline_message": settings.get("offline_message", ""),
        "work_hours": settings.get("work_hours", ""),
        "accent_color": settings.get("accent_color", "#2563eb"),
        "bot_name": settings.get("bot_name", "智能助手"),
        "agent_online": online_agents,
        "in_work_hours": in_hours,
        # 是否真正有人能在工作时间内接待
        "accepting": online_agents and in_hours,
        "lead_enabled": True,
    }


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def limit(request: Request, bucket: str, budget: int, window: int = 60,
          identity: str | None = None) -> None:
    key = identity or client_ip(request)
    if not ratelimit.allow(bucket, key, budget, window):
        raise HTTPException(status_code=429, detail="操作过于频繁，请稍后再试")


async def current_agent(request: Request) -> dict:
    token = ""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
    if not token:
        token = request.cookies.get("kefu_token", "")
    if not token:
        token = request.query_params.get("token", "")
    payload = auth.read_token(token, request.app.state.secret) if token else None
    if not payload:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    agent = db.get_agent(int(payload.get("sub", 0)))
    if not agent:
        raise HTTPException(status_code=401, detail="账号不存在")
    db.execute("UPDATE agents SET last_seen_at = ? WHERE id = ?", (db.now(), agent["id"]))
    return agent


async def admin_only(agent: dict = Depends(current_agent)) -> dict:
    if agent["role"] != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return agent


def shape(conv: dict | None) -> dict | None:
    return conv


async def push_message(message: dict, conversation: dict) -> None:
    payload = {
        "type": "message",
        "message": message,
        "conversation": conversation,
    }
    await hub.to_conv(conversation["id"], payload)
    # Agents subscribe per-connection rather than per-conversation so that any
    # open workbench stays in sync, including conversations it is not viewing.
    await hub.to_agents(payload)


async def relay_typing(conversation_id: int, who: str) -> None:
    payload = {"type": "typing", "who": who, "conversation_id": conversation_id}
    await hub.to_conv(conversation_id, payload)
    await hub.to_agents(payload)


async def push_conversation(conversation: dict, event: str = "conversation") -> None:
    await hub.to_agents({"type": event, "conversation": conversation})
    await hub.to_conv(
        conversation["id"], {"type": "conversation", "conversation": conversation}
    )


# --------------------------------------------------------------------------- #
# schemas
# --------------------------------------------------------------------------- #
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class VisitorSessionIn(BaseModel):
    token: str | None = None
    source: str = ""
    referer: str = ""
    ua: str = ""


class VisitorMessageIn(BaseModel):
    token: str
    content: str = Field(min_length=1, max_length=4000)
    kind: str = "text"
    client_msg_id: str | None = None


class RatingIn(BaseModel):
    token: str
    score: int = 5
    comment: str = ""


class AgentMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    kind: str = "text"
    client_msg_id: str | None = None


class TransferIn(BaseModel):
    agent_id: int


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=1000)


class LeadIn(BaseModel):
    token: str = ""
    name: str = Field(min_length=1, max_length=64)
    contact: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=2000)


class StatusIn(BaseModel):
    status: str


class LeadUpdateIn(BaseModel):
    status: str
    note: str = Field(default="", max_length=2000)


class ProfileIn(BaseModel):
    display_name: str | None = None
    status: str | None = None


class AgentCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    display_name: str = Field(min_length=1, max_length=64)
    role: str = "agent"


class AgentUpdateIn(BaseModel):
    display_name: str | None = None
    role: str | None = None
    status: str | None = None
    password: str | None = None


class QuickReplyIn(BaseModel):
    title: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=2000)
    scope: str = "personal"          # personal | public


class QuickReplyPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=64)
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    scope: str | None = None


class AutoReplyIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=64)
    match_type: str = "contains"
    reply: str = Field(min_length=1, max_length=2000)
    enabled: bool = True


class AutoReplyPatch(BaseModel):
    keyword: str | None = None
    match_type: str | None = None
    reply: str | None = None
    enabled: bool | None = None


class SettingsIn(BaseModel):
    settings: dict[str, str]


class WecomBotIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=64)
    aes_key: str = Field(min_length=43, max_length=43)
    enabled: bool = True
    auto_reply_enabled: bool = True
    fallback_message: str = Field(default="已收到您的问题，客服将尽快接入。", max_length=2000)
    welcome_message: str = Field(default="", max_length=2000)


class WecomBotPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    token: str | None = Field(default=None, min_length=1, max_length=64)
    aes_key: str | None = Field(default=None, min_length=43, max_length=43)
    enabled: bool | None = None
    auto_reply_enabled: bool | None = None
    fallback_message: str | None = Field(default=None, max_length=2000)
    welcome_message: str | None = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# auth
# --------------------------------------------------------------------------- #
@app.post("/api/auth/login")
async def login(body: LoginIn, request: Request, response: Response):
    limit(request, "login", budget=20, window=60)
    agent = db.get_agent_by_username(body.username.strip())
    if not agent or not auth.verify_password(body.password, agent["password_hash"]):
        db.audit("login_failed", None, body.username.strip()[:64],
                 "密码错误或账号不存在", client_ip(request))
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = auth.sign_token(
        {"sub": agent["id"], "role": agent["role"]}, request.app.state.secret
    )
    if agent["status"] == "offline":
        db.update_agent(agent["id"], status="online")
    db.execute("UPDATE agents SET last_seen_at = ? WHERE id = ?", (db.now(), agent["id"]))
    response.set_cookie(
        "kefu_token", token, httponly=True, samesite="lax", max_age=config.TOKEN_TTL
    )
    db.audit("login", agent, "", "", client_ip(request))
    return {"token": token, "agent": public_agent(db.get_agent(agent["id"]))}


@app.get("/api/auth/me")
async def me(agent: dict = Depends(current_agent)):
    return {"agent": public_agent(agent)}


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response, agent: dict = Depends(current_agent)):
    db.update_agent(agent["id"], status="offline")
    db.audit("logout", agent, "", "", client_ip(request))
    response.delete_cookie("kefu_token")
    await hub.to_agents({"type": "presence", "online": hub.online_agent_ids()})
    return {"ok": True}


@app.patch("/api/agents/me")
async def update_me(body: ProfileIn, agent: dict = Depends(current_agent)):
    if body.status and body.status not in ("online", "busy", "offline"):
        raise HTTPException(status_code=400, detail="非法状态")
    fields: dict[str, Any] = {}
    if body.display_name:
        fields["display_name"] = body.display_name.strip()[:64]
    if body.status:
        fields["status"] = body.status
    db.update_agent(agent["id"], **fields)
    row = db.get_agent(agent["id"])
    await hub.to_agents({"type": "presence", "online": hub.online_agent_ids()})
    return {"agent": public_agent(row)}


# --------------------------------------------------------------------------- #
# agents (admin)
# --------------------------------------------------------------------------- #
@app.get("/api/agents")
async def agents_list(agent: dict = Depends(current_agent)):
    return {"agents": [public_agent(r) | {"active_count": r.get("active_count", 0)} for r in db.list_agents()]}


@app.post("/api/agents")
async def agents_create(body: AgentCreateIn, admin: dict = Depends(admin_only)):
    if db.get_agent_by_username(body.username.strip()):
        raise HTTPException(status_code=409, detail="用户名已存在")
    if body.role not in ("admin", "agent"):
        raise HTTPException(status_code=400, detail="非法角色")
    aid = db.create_agent(
        body.username.strip(), body.password, body.display_name.strip(), body.role
    )
    db.audit("agent_create", admin, f"agent:{aid}", body.username.strip())
    return {"agent": public_agent(db.get_agent(aid))}


@app.patch("/api/agents/{agent_id}")
async def agents_update(agent_id: int, body: AgentUpdateIn, admin: dict = Depends(admin_only)):
    target = db.get_agent(agent_id)
    if not target:
        raise HTTPException(status_code=404, detail="坐席不存在")
    fields: dict[str, Any] = {}
    if body.display_name:
        fields["display_name"] = body.display_name.strip()[:64]
    if body.role in ("admin", "agent"):
        fields["role"] = body.role
    if body.status in ("online", "busy", "offline"):
        fields["status"] = body.status
    if body.password:
        if len(body.password) < 6:
            raise HTTPException(status_code=400, detail="密码至少 6 位")
        fields["password_hash"] = auth.hash_password(body.password)
    db.update_agent(agent_id, **fields)
    db.audit("agent_update", admin, f"agent:{agent_id}", ",".join(fields.keys()))
    return {"agent": public_agent(db.get_agent(agent_id))}


@app.delete("/api/agents/{agent_id}")
async def agents_delete(agent_id: int, admin: dict = Depends(admin_only)):
    if agent_id == admin["id"]:
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    if not db.get_agent(agent_id):
        raise HTTPException(status_code=404, detail="坐席不存在")
    db.delete_agent(agent_id)
    db.audit("agent_delete", admin, f"agent:{agent_id}")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# visitor side
# --------------------------------------------------------------------------- #
def _visitor_from_token(token: str) -> dict:
    visitor = db.get_visitor_by_token(token)
    if not visitor:
        raise HTTPException(status_code=401, detail="访客身份无效")
    db.touch_visitor(visitor["id"])
    return visitor


def _snapshot(visitor: dict, conversation: dict) -> dict:
    db.mark_read(conversation["id"], "visitor")
    detail = db.conversation_detail(conversation["id"]) or conversation
    return {
        "token": visitor["token"],
        "visitor": {"id": visitor["id"], "name": visitor["name"]},
        "conversation": detail,
        "messages": db.list_messages(conversation["id"], 0, 300),
        "config": public_config(),
    }


@app.post("/api/visitor/session")
async def visitor_session(body: VisitorSessionIn, request: Request):
    visitor = db.get_visitor_by_token(body.token) if body.token else None
    if visitor:
        db.touch_visitor(visitor["id"])
    else:
        ip = request.client.host if request.client else ""
        ua = body.ua or request.headers.get("user-agent", "")
        visitor = db.create_visitor(ip, ua[:400], (body.referer or "")[:500])
    conversation = db.open_conversation(visitor["id"], body.source[:200])
    snapshot = _snapshot(visitor, conversation)
    # 无论是否已自动分配，都通知在线客服，否则新会话不会实时出现在列表里
    await hub.to_agents(
        {"type": "conversation:new", "conversation": db.conversation_detail(conversation["id"])}
    )
    return snapshot


@app.get("/api/visitor/state")
async def visitor_state(token: str = Query("")):
    visitor = _visitor_from_token(token)
    conversation = db.open_conversation(visitor["id"])
    return _snapshot(visitor, conversation)


@app.post("/api/visitor/message")
async def visitor_message(body: VisitorMessageIn, request: Request):
    # 以访客令牌为准（同一出口 IP 下可能有多个真实访客），IP 只做粗粒度兜底
    limit(request, "visitor-message-token", budget=30, window=60, identity=body.token)
    limit(request, "visitor-message-ip", budget=120, window=60)
    visitor = _visitor_from_token(body.token)
    conversation = db.open_conversation(visitor["id"])
    message = await handle_visitor_message(
        visitor, conversation, body.content, body.kind, body.client_msg_id
    )
    return {"message": message}


@app.post("/api/visitor/rating")
async def visitor_rating(body: RatingIn):
    visitor = _visitor_from_token(body.token)
    row = db.q1(
        "SELECT * FROM conversations WHERE visitor_id = ? ORDER BY id DESC LIMIT 1",
        (visitor["id"],),
    )
    if not row:
        raise HTTPException(status_code=404, detail="会话不存在")
    db.rate_conversation(row["id"], body.score, body.comment)
    detail = db.conversation_detail(row["id"])
    await push_conversation(detail)
    return {"ok": True, "conversation": detail}


@app.get("/api/public/config")
async def public_config_endpoint():
    return public_config()


# --------------------------------------------------------------------------- #
# Enterprise WeChat intelligent bot channel
# --------------------------------------------------------------------------- #
@app.get("/api/admin/wecom/bots")
async def wecom_bots(admin: dict = Depends(admin_only)):
    rows = []
    for bot in db.list_wecom_bots():
        item = wecom.service.public_bot(bot)
        item["conversation_count"] = db.q1(
            "SELECT COUNT(*) AS n FROM conversations WHERE source = ?",
            (f"wecom:{bot['id']}",),
        )["n"]
        rows.append(item)
    return {"bots": rows}


@app.post("/api/admin/wecom/bots")
async def wecom_bot_create(body: WecomBotIn, request: Request, admin: dict = Depends(admin_only)):
    values = body.model_dump()
    values["name"] = values["name"].strip()
    values["token"] = values["token"].strip()
    values["aes_key"] = values["aes_key"].strip()
    try:
        wecom.service.validate_secret_fields(values)
    except wecom.service.WecomError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    bot = db.create_wecom_bot(**values)
    db.audit("wecom_bot_create", admin, f"wecom:{bot['id']}", bot["name"], client_ip(request))
    return {"bot": wecom.service.public_bot(bot)}


@app.patch("/api/admin/wecom/bots/{bot_id}")
async def wecom_bot_update(
    bot_id: int, body: WecomBotPatch, request: Request, admin: dict = Depends(admin_only)
):
    bot = db.get_wecom_bot(bot_id)
    if not bot:
        raise HTTPException(status_code=404, detail="机器人不存在")
    values = body.model_dump(exclude_unset=True)
    for key in ("token", "aes_key"):
        if key in values:
            values[key] = str(values[key]).strip()
            if not values[key]:
                values.pop(key)
    if "name" in values:
        values["name"] = values["name"].strip()
    try:
        wecom.service.validate_secret_fields(values, bot)
    except wecom.service.WecomError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    bot = db.update_wecom_bot(bot_id, **values)
    db.audit("wecom_bot_update", admin, f"wecom:{bot_id}", "", client_ip(request))
    return {"bot": wecom.service.public_bot(bot)}


@app.delete("/api/admin/wecom/bots/{bot_id}")
async def wecom_bot_delete(bot_id: int, request: Request, admin: dict = Depends(admin_only)):
    bot = db.get_wecom_bot(bot_id)
    if not bot:
        raise HTTPException(status_code=404, detail="机器人不存在")
    active = db.q1(
        "SELECT COUNT(*) AS n FROM conversations WHERE source = ? AND status IN ('queued','active')",
        (f"wecom:{bot_id}",),
    )["n"]
    if active:
        raise HTTPException(status_code=409, detail="请先结束该机器人关联的进行中会话")
    db.delete_wecom_bot(bot_id)
    db.audit("wecom_bot_delete", admin, f"wecom:{bot_id}", bot["name"], client_ip(request))
    return {"ok": True}


def _wecom_signature_params(request: Request) -> tuple[str, str, str]:
    return (
        request.query_params.get("msg_signature", ""),
        request.query_params.get("timestamp", ""),
        request.query_params.get("nonce", ""),
    )


@app.get("/api/wecom/callback")
@app.get("/api/wecom/callback/{bot_id}")
async def wecom_verify(request: Request, bot_id: int = 0):
    signature, timestamp, nonce = _wecom_signature_params(request)
    echostr = request.query_params.get("echostr", "")
    try:
        bot = wecom.service.resolve_bot(bot_id, timestamp, nonce, signature)
        plaintext = wecom.crypto.verify_url(
            bot["token"], bot["aes_key"], timestamp, nonce, signature, echostr
        )
    except (wecom.service.WecomError, wecom.crypto.WecomCryptoError) as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return PlainTextResponse(plaintext)


@app.post("/api/wecom/callback")
@app.post("/api/wecom/callback/{bot_id}")
async def wecom_callback(request: Request, bot_id: int = 0):
    limit(request, "wecom-callback-ip", budget=600, window=60)
    signature, timestamp, nonce = _wecom_signature_params(request)
    try:
        bot = wecom.service.resolve_bot(bot_id, timestamp, nonce, signature)
        raw = await request.body()
        if len(raw) > 1024 * 1024:
            raise wecom.service.WecomError("回调内容过大", 413)
        envelope = json.loads(raw or b"{}")
        encrypted = str(envelope.get("encrypt") or "")
        if not encrypted:
            raise wecom.crypto.WecomCryptoError("回调缺少 encrypt 字段")
        payload = wecom.crypto.decrypt_json(encrypted, bot["aes_key"])
        reply = await wecom.service.process_callback(bot, payload)
    except (wecom.service.WecomError, wecom.crypto.WecomCryptoError) as exc:
        status = exc.status_code if isinstance(exc, wecom.service.WecomError) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="回调请求不是有效 JSON") from exc
    if reply is None:
        return Response(status_code=200, content="")
    encrypted_reply = wecom.crypto.reply_envelope(
        reply, bot["token"], bot["aes_key"], timestamp, nonce
    )
    return Response(content=encrypted_reply, media_type="application/json")


# --------------------------------------------------------------------------- #
# agent side: conversations
# --------------------------------------------------------------------------- #
@app.get("/api/conversations")
async def conversations(
    status: str = Query(""),
    keyword: str = Query(""),
    mine: bool = Query(False),
    unread: bool = Query(False),
    limit: int = Query(60, ge=1, le=200),
    offset: int = Query(0, ge=0),
    agent: dict = Depends(current_agent),
):
    visible_to = agent["id"] if agent["role"] != "admin" and mine else None
    if agent["role"] != "admin" and not mine:
        # 普通客服默认也不会看到他人名下的会话，避免越权浏览
        visible_to = agent["id"]
    rows = db.list_conversations(
        status or None, None, keyword, limit, offset,
        visible_to=visible_to, unread_only=unread,
    )
    return {"conversations": rows}


@app.get("/api/search")
async def search(
    q: str = Query("", min_length=1, max_length=100),
    agent: dict = Depends(current_agent),
):
    hits = db.search_messages(q, limit=60)
    if agent["role"] != "admin":
        allowed = {c["id"] for c in db.list_conversations(
            limit=500, visible_to=agent["id"])}
        hits = [h for h in hits if h["conversation_id"] in allowed]
    return {"query": q, "results": hits}


@app.get("/api/conversations/export.csv")
async def conversations_export(admin: dict = Depends(admin_only)):
    rows = db.q(
        "SELECT c.id, v.name AS visitor, a.display_name AS agent_name, c.status,"
        " c.source, c.created_at, c.accepted_at, c.closed_at, c.rating,"
        " c.rating_comment, (SELECT COUNT(*) FROM messages m"
        " WHERE m.conversation_id = c.id) AS message_count"
        " FROM conversations c JOIN visitors v ON v.id = c.visitor_id"
        " LEFT JOIN agents a ON a.id = c.agent_id ORDER BY c.id DESC LIMIT 5000"
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["会话ID", "访客", "客服", "状态", "来源", "创建时间", "接入时间", "结束时间",
         "满意度", "评价内容", "消息数"]
    )
    for r in rows:
        writer.writerow(
            [
                r["id"], r["visitor"], r["agent_name"] or "", r["status"], r["source"] or "",
                _fmt(r["created_at"]), _fmt(r["accepted_at"]), _fmt(r["closed_at"]),
                r["rating"] or "", r["rating_comment"] or "", r["message_count"],
            ]
        )
    return Response(
        "\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="conversations.csv"'},
    )


def _fmt(ts: int | None) -> str:
    if not ts:
        return ""
    from datetime import datetime

    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


@app.get("/api/conversations/{cid}")
async def conversation_detail(cid: int, agent: dict = Depends(current_agent)):
    detail = db.conversation_detail(cid)
    if not detail:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not _owns(detail, agent):
        raise HTTPException(status_code=403, detail="该会话由其他客服接待，无权查看")
    db.mark_read(cid, "agent")
    return {"conversation": detail, "messages": db.list_messages(cid, 0, 500)}


@app.patch("/api/conversations/{cid}/note")
async def conversation_note(
    cid: int, body: NoteIn, agent: dict = Depends(current_agent)
):
    detail = db.conversation_detail(cid)
    if not detail:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not _owns(detail, agent):
        raise HTTPException(status_code=403, detail="无权修改该会话")
    updated = db.set_conversation_note(cid, body.note.strip())
    await hub.to_agents({"type": "conversation", "conversation": updated})
    db.audit("note_update", agent, f"conversation:{cid}")
    return {"conversation": updated}


@app.get("/api/conversations/{cid}/messages")
async def conversation_messages(
    cid: int, after_id: int = 0, agent: dict = Depends(current_agent)
):
    if not db.get_conversation(cid):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"messages": db.list_messages(cid, after_id, 500)}


@app.post("/api/conversations/{cid}/messages")
async def agent_send(cid: int, body: AgentMessageIn, agent: dict = Depends(current_agent)):
    conversation = db.get_conversation(cid)
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在")
    if conversation["status"] == "closed":
        raise HTTPException(status_code=409, detail="会话已结束")
    message = await handle_agent_message(
        agent, conversation, body.content, body.kind, body.client_msg_id
    )
    return {"message": message}


@app.post("/api/conversations/{cid}/messages/{mid}/retry")
async def agent_retry(cid: int, mid: int, agent: dict = Depends(current_agent)):
    conversation = db.get_conversation(cid)
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not _owns(conversation, agent):
        raise HTTPException(status_code=409, detail="会话已分配给其他客服，请先转接")
    message = db.q1(
        "SELECT * FROM messages WHERE id = ? AND conversation_id = ? AND sender_type = 'agent'",
        (mid, cid),
    )
    if not message:
        raise HTTPException(status_code=404, detail="回复消息不存在")
    if message["delivery_status"] != "failed":
        raise HTTPException(status_code=409, detail="仅失败的企业微信消息可以重试")
    detail = db.conversation_detail(cid)
    message = await wecom.service.deliver_agent_message(message, detail)
    await push_message(message, detail)
    return {"message": message}


@app.post("/api/conversations/{cid}/accept")
async def conversation_accept(cid: int, agent: dict = Depends(current_agent)):
    conversation = db.get_conversation(cid)
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在")
    if conversation["status"] == "closed":
        raise HTTPException(status_code=409, detail="会话已结束")
    if not _owns(conversation, agent):
        raise HTTPException(status_code=409, detail="会话已由其他客服接待")
    detail = db.accept_conversation(cid, agent["id"])
    await _system_note(cid, f"{agent['display_name']} 已接入会话")
    detail = db.conversation_detail(cid)
    await push_conversation(detail, "conversation:update")
    db.audit("accept", agent, f"conversation:{cid}")
    return {"conversation": detail}


@app.post("/api/conversations/{cid}/transfer")
async def conversation_transfer(
    cid: int, body: TransferIn, request: Request,
    agent: dict = Depends(current_agent),
):
    conversation = db.get_conversation(cid)
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not _owns(conversation, agent):
        raise HTTPException(status_code=403, detail="无权转接该会话")

    # agent_id = 0 表示退回排队，等待任意在线客服接入
    if body.agent_id == 0:
        db.execute(
            "UPDATE conversations SET agent_id = NULL, status = 'queued',"
            " accepted_at = NULL WHERE id = ?",
            (cid,),
        )
        await _system_note(cid, f"{agent['display_name']} 已将会话退回排队")
        detail = db.conversation_detail(cid)
        await push_conversation(detail, "conversation:update")
        await hub.to_agents({"type": "conversation:new", "conversation": detail})
        db.audit("transfer_queue", agent, f"conversation:{cid}", "", client_ip(request))
        return {"conversation": detail}

    target = db.get_agent(body.agent_id)
    if not target:
        raise HTTPException(status_code=404, detail="目标坐席不存在")
    if target["id"] == conversation["agent_id"]:
        raise HTTPException(status_code=400, detail="该会话已由目标坐席接待")
    if target["status"] not in ("online", "busy"):
        raise HTTPException(
            status_code=409,
            detail=f"{target['display_name']} 当前{db_status_text(target['status'])}，无法接收会话",
        )

    db.transfer_conversation(cid, target["id"])
    await _system_note(cid, f"会话已转接给 {target['display_name']}")
    detail = db.conversation_detail(cid)
    await push_conversation(detail, "conversation:update")
    db.audit(
        "transfer", agent, f"conversation:{cid}",
        f"-> {target['username']}", client_ip(request),
    )
    return {"conversation": detail}


def db_status_text(status: str) -> str:
    return {"online": "在线", "busy": "忙碌", "offline": "离线"}.get(status, status)


@app.post("/api/conversations/{cid}/close")
async def conversation_close(cid: int, agent: dict = Depends(current_agent)):
    conversation = db.get_conversation(cid)
    if not conversation:
        raise HTTPException(status_code=404, detail="会话不存在")
    db.close_conversation(cid)
    await _system_note(cid, "会话已结束，感谢您的咨询")
    detail = db.conversation_detail(cid)
    await push_conversation(detail, "conversation:update")
    db.audit("close", agent, f"conversation:{cid}")
    return {"conversation": detail}


@app.post("/api/conversations/{cid}/read")
async def conversation_read(cid: int, agent: dict = Depends(current_agent)):
    db.mark_read(cid, "agent")
    detail = db.conversation_detail(cid)
    await hub.to_agents({"type": "conversation", "conversation": detail})
    return {"ok": True}


# --------------------------------------------------------------------------- #
# settings / quick replies / auto replies / stats
# --------------------------------------------------------------------------- #
@app.get("/api/settings")
async def settings_get(agent: dict = Depends(current_agent)):
    return {"settings": db.all_settings()}


@app.put("/api/settings")
async def settings_put(body: SettingsIn, admin: dict = Depends(admin_only)):
    allowed = {
        "site_name", "welcome_message", "offline_message", "work_hours",
        "auto_assign", "bot_name", "auto_reply_enabled", "accent_color",
    }
    for key, value in body.settings.items():
        if key not in allowed:
            continue
        value = str(value)[:1000]
        if key == "accent_color":
            import re
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise HTTPException(status_code=400, detail="主题色必须为 #RRGGBB 格式")
        if key == "work_hours" and value.strip() and db.parse_work_hours(value) is None:
            raise HTTPException(status_code=400, detail="服务时间格式应为 09:00-18:00")
        db.set_setting(key, value)
    db.audit("settings_update", admin, "settings", ",".join(sorted(body.settings)))
    return {"settings": db.all_settings()}


@app.get("/api/quick-replies")
async def quick_replies(agent: dict = Depends(current_agent)):
    return {"quick_replies": db.list_quick_replies(agent["id"])}


@app.post("/api/quick-replies")
async def quick_reply_create(body: QuickReplyIn, agent: dict = Depends(current_agent)):
    if body.scope == "public" and agent["role"] != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可创建公共话术")
    owner = None if body.scope == "public" else agent["id"]
    rid = db.add_quick_reply(body.title.strip(), body.content.strip(), owner)
    db.audit("quick_create", agent, f"quick:{rid}", body.title.strip()[:64])
    return {"quick_reply": db.get_quick_reply(rid)}


@app.patch("/api/quick-replies/{rid}")
async def quick_reply_update(rid: int, body: QuickReplyPatch, agent: dict = Depends(current_agent)):
    row = db.get_quick_reply(rid)
    if not row:
        raise HTTPException(status_code=404, detail="话术不存在")
    if row["agent_id"] is not None and row["agent_id"] != agent["id"] and agent["role"] != "admin":
        raise HTTPException(status_code=403, detail="只能编辑自己的话术")
    scope = body.scope or ("personal" if row["agent_id"] else "public")
    if scope not in ("personal", "public"):
        raise HTTPException(status_code=400, detail="无效的话术归属")
    if scope == "public" and agent["role"] != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可设置公共话术")
    title = (body.title if body.title is not None else row["title"]).strip()
    content = (body.content if body.content is not None else row["content"]).strip()
    owner = None if scope == "public" else (agent["id"] if agent["role"] == "admin" else row["agent_id"])
    db.execute("UPDATE quick_replies SET title = ?, content = ?, agent_id = ? WHERE id = ?",
               (title, content, owner, rid))
    db.audit("quick_update", agent, f"quick:{rid}", title[:64])
    return {"quick_reply": db.get_quick_reply(rid)}


@app.delete("/api/quick-replies/{rid}")
async def quick_reply_delete(rid: int, agent: dict = Depends(current_agent)):
    row = db.get_quick_reply(rid)
    if not row:
        raise HTTPException(status_code=404, detail="话术不存在")
    if row["agent_id"] is not None and row["agent_id"] != agent["id"] and agent["role"] != "admin":
        raise HTTPException(status_code=403, detail="只能删除自己的话术")
    if row["agent_id"] is None and agent["role"] != "admin":
        raise HTTPException(status_code=403, detail="公共话术需要管理员删除")
    db.delete_quick_reply(rid)
    db.audit("quick_delete", agent, f"quick:{rid}", row["title"][:64])
    return {"ok": True}


@app.get("/api/auto-replies")
async def auto_replies(admin: dict = Depends(admin_only)):
    return {"auto_replies": db.list_auto_replies()}


@app.post("/api/auto-replies")
async def auto_reply_create(request: Request, body: AutoReplyIn, admin: dict = Depends(admin_only)):
    rid = db.execute(
        "INSERT INTO auto_replies(keyword, match_type, reply, enabled, created_at)"
        " VALUES(?,?,?,?,?)",
        (
            body.keyword.strip(),
            "exact" if body.match_type == "exact" else "contains",
            body.reply.strip(),
            1 if body.enabled else 0,
            db.now(),
        ),
    )
    db.audit("auto_create", admin, f"auto:{rid}", body.keyword.strip()[:64], client_ip(request))
    return {"auto_reply": db.q1("SELECT * FROM auto_replies WHERE id = ?", (rid,))}


@app.patch("/api/auto-replies/{rid}")
async def auto_reply_update(request: Request, rid: int, body: AutoReplyPatch, admin: dict = Depends(admin_only)):
    if not db.q1("SELECT id FROM auto_replies WHERE id = ?", (rid,)):
        raise HTTPException(status_code=404, detail="规则不存在")
    fields: dict[str, Any] = {}
    if body.keyword:
        fields["keyword"] = body.keyword.strip()
    if body.match_type in ("contains", "exact"):
        fields["match_type"] = body.match_type
    if body.reply:
        fields["reply"] = body.reply.strip()
    if body.enabled is not None:
        fields["enabled"] = 1 if body.enabled else 0
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE auto_replies SET {sets} WHERE id = ?", (*fields.values(), rid))
    db.audit("auto_update", admin, f"auto:{rid}", ",".join(sorted(fields)), client_ip(request))
    return {"auto_reply": db.q1("SELECT * FROM auto_replies WHERE id = ?", (rid,))}


@app.delete("/api/auto-replies/{rid}")
async def auto_reply_delete(request: Request, rid: int, admin: dict = Depends(admin_only)):
    db.execute("DELETE FROM auto_replies WHERE id = ?", (rid,))
    db.audit("auto_delete", admin, f"auto:{rid}", "", client_ip(request))
    return {"ok": True}


@app.get("/api/stats/overview")
async def stats(agent: dict = Depends(current_agent), days: int = Query(7, ge=1, le=30)):
    data = db.stats_overview(days)
    data["online"] = hub.online_agent_ids()
    return data


@app.get("/api/stats/agents")
async def stats_agents(admin: dict = Depends(admin_only), days: int = Query(7, ge=1, le=90)):
    return {"days": days, "agents": db.agent_performance(days)}


@app.get("/api/stats/ratings")
async def stats_ratings(admin: dict = Depends(admin_only), days: int = Query(30, ge=1, le=365)):
    return db.rating_breakdown(days)


# --------------------------------------------------------------------------- #
# offline leads
# --------------------------------------------------------------------------- #
@app.post("/api/visitor/lead")
async def visitor_lead(body: LeadIn, request: Request):
    limit(request, "lead", budget=10, window=300)
    visitor = db.get_visitor_by_token(body.token) if body.token else None
    conversation = db.open_conversation(visitor["id"]) if visitor else None
    lead = db.create_lead(
        body.name, body.contact, body.content,
        conversation["id"] if conversation else None,
        visitor["id"] if visitor else None,
    )
    if conversation:
        note = db.add_message(
            conversation["id"], "system",
            f"访客留言：{body.name} / {body.contact} / {body.content}",
            sender_name="留言",
        )
        await push_message(note, db.conversation_detail(conversation["id"]))
        await hub.to_agents({"type": "lead", "lead": lead})
    db.audit("lead", None, f"lead:{lead['id']}", body.contact[:60], client_ip(request))
    return {"ok": True, "lead": {"id": lead["id"]}}


@app.get("/api/leads")
async def leads_list(admin: dict = Depends(admin_only), status: str = Query("")):
    return {"leads": db.list_leads(status or None)}


@app.patch("/api/leads/{lead_id}")
async def lead_update(request: Request, lead_id: int, body: LeadUpdateIn, admin: dict = Depends(admin_only)):
    if body.status not in ("new", "handled"):
        raise HTTPException(status_code=400, detail="非法状态")
    if not db.q1("SELECT id FROM leads WHERE id = ?", (lead_id,)):
        raise HTTPException(status_code=404, detail="留言不存在")
    db.mark_lead(lead_id, body.status, body.note, admin["id"])
    db.audit("lead_update", admin, f"lead:{lead_id}", body.status, client_ip(request))
    return {"ok": True, "lead": db.q1("SELECT * FROM leads WHERE id = ?", (lead_id,))}


@app.get("/api/leads/export.csv")
async def leads_export(admin: dict = Depends(admin_only)):
    rows = db.list_leads(None, 5000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["留言ID", "姓名", "联系方式", "留言内容", "状态", "跟进备注", "处理人", "处理时间", "会话ID", "提交时间"])
    for r in rows:
        writer.writerow([
            r["id"], r["name"], r["contact"], r["content"],
            "已处理" if r["status"] == "handled" else "待处理",
            r.get("followup_note") or "",
            next((a["display_name"] for a in db.list_agents() if a["id"] == r.get("handled_by")), ""),
            _fmt(r.get("handled_at")),
            r["conversation_id"] or "", _fmt(r["created_at"]),
        ])
    return Response(
        "\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="leads.csv"'},
    )


@app.get("/api/audit")
async def audit_list(admin: dict = Depends(admin_only), limit: int = Query(100, ge=1, le=500)):
    return {"logs": db.list_audit(limit)}


@app.get("/api/admin/backup")
async def backup(admin: dict = Depends(admin_only)):
    """Download a consistent snapshot of the SQLite database."""
    if not config.DB_PATH.exists():
        raise HTTPException(status_code=404, detail="数据库尚未初始化")
    db.execute("PRAGMA wal_checkpoint(FULL)")
    stamp = __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S")
    db.audit("backup", admin, "db", "", "")
    return FileResponse(
        config.DB_PATH,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="openkefu-{stamp}.db"'},
    )


# --------------------------------------------------------------------------- #
# upload
# --------------------------------------------------------------------------- #
@app.post("/api/upload")
async def upload(request: Request, token: str = Query("")):
    limit(request, "upload", budget=30, window=60)
    agent_ok = bool(auth.read_token(token, request.app.state.secret))
    visitor_ok = bool(db.get_visitor_by_token(token))
    if not (agent_ok or visitor_ok):
        raise HTTPException(status_code=401, detail="上传凭证无效")
    content_type = (request.headers.get("content-type") or "").split(";")[0]
    if not content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="仅支持图片")
    body = await request.body()
    if len(body) > config.MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="图片超过大小限制")
    if not body:
        raise HTTPException(status_code=400, detail="空文件")
    ext = mimetypes.guess_extension(content_type) or ".png"
    if ext == ".jpe":
        ext = ".jpg"
    name = f"{uuid.uuid4().hex}{ext}"
    (config.UPLOAD_DIR / name).write_bytes(body)
    return {"url": f"/uploads/{name}"}


# --------------------------------------------------------------------------- #
# message handlers shared by REST and WebSocket
# --------------------------------------------------------------------------- #
async def _system_note(cid: int, text: str) -> None:
    msg = db.add_message(cid, "system", text, sender_name="系统")
    await push_message(msg, db.conversation_detail(cid))


async def handle_visitor_message(
    visitor: dict,
    conversation: dict,
    content: str,
    kind: str = "text",
    client_msg_id: str | None = None,
) -> dict:
    cid = conversation["id"]
    if conversation["status"] == "closed":
        conversation = db.open_conversation(visitor["id"])
        cid = conversation["id"]
    if client_msg_id:
        dup = db.q1(
            "SELECT * FROM messages WHERE conversation_id = ? AND client_msg_id = ?",
            (cid, client_msg_id),
        )
        if dup:
            return dup

    content = content.strip()
    message = db.add_message(
        cid, "visitor", content, sender_id=visitor["id"],
        sender_name=visitor["name"], kind=kind, client_msg_id=client_msg_id,
    )
    detail = db.conversation_detail(cid)
    await push_message(message, detail)

    if conversation["status"] == "queued" and not conversation["agent_id"]:
        await _maybe_auto_reply(detail, content)
    return message


async def _maybe_auto_reply(conversation: dict, text: str) -> None:
    cid = conversation["id"]
    if db.get_setting("auto_reply_enabled", "1") == "1":
        rule = db.match_auto_reply(text)
        if rule:
            bot = db.add_message(
                cid, "bot", rule["reply"],
                sender_name=db.get_setting("bot_name", "智能助手"),
            )
            await push_message(bot, db.conversation_detail(cid))

    # Nobody is online: make sure the visitor knows they can leave a message,
    # even when a keyword rule already answered.
    if db.q1("SELECT COUNT(*) AS n FROM agents WHERE status IN ('online','busy')")["n"]:
        return

    offline = db.get_setting("offline_message", "")
    if not offline:
        return
    already = db.q1(
        "SELECT id FROM messages WHERE conversation_id = ? AND sender_type = 'system'"
        " AND content = ?",
        (cid, offline),
    )
    if already:
        return
    note = db.add_message(cid, "system", offline, sender_name="系统")
    await push_message(note, db.conversation_detail(cid))


def _owns(conversation: dict, agent: dict) -> bool:
    """A conversation can be handled by its owner, by anyone if unassigned, or by an admin."""
    owner = conversation.get("agent_id")
    return not owner or owner == agent["id"] or agent["role"] == "admin"


async def handle_agent_message(
    agent: dict,
    conversation: dict,
    content: str,
    kind: str = "text",
    client_msg_id: str | None = None,
) -> dict:
    cid = conversation["id"]
    if not _owns(conversation, agent):
        raise HTTPException(status_code=409, detail="会话已分配给其他客服，请先转接")
    if conversation["status"] == "queued" or not conversation["agent_id"]:
        db.accept_conversation(cid, agent["id"])
        conversation = db.conversation_detail(cid)
        await push_conversation(conversation, "conversation:update")

    if client_msg_id:
        dup = db.q1(
            "SELECT * FROM messages WHERE conversation_id = ? AND client_msg_id = ?",
            (cid, client_msg_id),
        )
        if dup:
            return dup

    message = db.add_message(
        cid, "agent", content.strip(), sender_id=agent["id"],
        sender_name=agent["display_name"], kind=kind, client_msg_id=client_msg_id,
    )
    db.execute("UPDATE conversations SET unread_agent = 0 WHERE id = ?", (cid,))
    detail = db.conversation_detail(cid)
    await push_message(message, detail)
    if str(detail.get("source") or "").startswith("wecom:"):
        message = await wecom.service.deliver_agent_message(message, detail)
        await push_message(message, detail)
    return message


# --------------------------------------------------------------------------- #
# WebSocket: agent
# --------------------------------------------------------------------------- #
@app.websocket("/ws/agent")
async def ws_agent(ws: WebSocket, token: str = Query("")):
    payload = auth.read_token(token, ws.app.state.secret) if token else None
    agent = db.get_agent(int(payload.get("sub", 0))) if payload else None
    if not agent:
        await ws.close(code=4401)
        return

    await ws.accept()
    hub.add_agent(agent["id"], ws)
    if agent["status"] == "offline":
        db.update_agent(agent["id"], status="online")
        agent = db.get_agent(agent["id"])
    await ws.send_json({"type": "ready", "agent": public_agent(agent)})
    await hub.to_agents({"type": "presence", "online": hub.online_agent_ids()})

    try:
        while True:
            data = await ws.receive_json()
            event = data.get("type")
            if event == "ping":
                await ws.send_json({"type": "pong"})
            elif event == "message":
                cid = int(data.get("conversation_id") or 0)
                conversation = db.get_conversation(cid)
                text = str(data.get("content") or "").strip()
                if not conversation or not text:
                    continue
                if conversation["status"] == "closed":
                    await ws.send_json({"type": "error", "detail": "会话已结束"})
                    continue
                try:
                    await handle_agent_message(
                        agent, conversation, text,
                        str(data.get("kind") or "text"),
                        data.get("client_msg_id"),
                    )
                except HTTPException as exc:
                    await ws.send_json({"type": "error", "detail": exc.detail})
            elif event == "typing":
                cid = int(data.get("conversation_id") or 0)
                if cid:
                    await relay_typing(cid, "agent")
            elif event == "read":
                cid = int(data.get("conversation_id") or 0)
                if cid:
                    db.mark_read(cid, "agent")
                    detail = db.conversation_detail(cid)
                    await hub.to_agents({"type": "conversation", "conversation": detail})
            elif event == "status":
                status = str(data.get("status") or "")
                if status in ("online", "busy", "offline"):
                    db.update_agent(agent["id"], status=status)
                    await hub.to_agents({"type": "presence", "online": hub.online_agent_ids()})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.remove_agent(agent["id"], ws)
        if not hub.agent_connected(agent["id"]):
            db.update_agent(agent["id"], status="offline")
        await hub.to_agents({"type": "presence", "online": hub.online_agent_ids()})


# --------------------------------------------------------------------------- #
# WebSocket: visitor
# --------------------------------------------------------------------------- #
@app.websocket("/ws/visitor")
async def ws_visitor(ws: WebSocket, token: str = Query(""), conversation_id: int = Query(0)):
    visitor = db.get_visitor_by_token(token) if token else None
    if not visitor:
        await ws.close(code=4401)
        return
    conversation = db.get_conversation(conversation_id) if conversation_id else None
    if not conversation or conversation["visitor_id"] != visitor["id"]:
        conversation = db.open_conversation(visitor["id"])
    if conversation["status"] == "closed":
        conversation = db.open_conversation(visitor["id"])

    await ws.accept()
    hub.add_conv(conversation["id"], ws)
    db.touch_visitor(visitor["id"])
    db.mark_read(conversation["id"], "visitor")
    detail = db.conversation_detail(conversation["id"])
    await ws.send_json(
        {
            "type": "ready",
            "conversation": detail,
            "messages": db.list_messages(conversation["id"], 0, 300),
            "config": public_config(),
        }
    )

    try:
        while True:
            data = await ws.receive_json()
            event = data.get("type")
            if event == "ping":
                await ws.send_json({"type": "pong"})
            elif event == "message":
                text = str(data.get("content") or "").strip()
                if not text:
                    continue
                current = db.get_conversation(conversation["id"])
                if not current:
                    continue
                await handle_visitor_message(
                    visitor, current, text,
                    str(data.get("kind") or "text"),
                    data.get("client_msg_id"),
                )
            elif event == "typing":
                await relay_typing(conversation["id"], "visitor")
            elif event == "read":
                db.mark_read(conversation["id"], "visitor")
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.remove_conv(conversation["id"], ws)


# --------------------------------------------------------------------------- #
# pages & static
# --------------------------------------------------------------------------- #
@app.get("/healthz")
async def healthz():
    return {"status": "ok", "time": db.now()}


def page(name: str):
    async def _page():
        return FileResponse(WEB_DIR / name, media_type="text/html; charset=utf-8")

    return _page


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/visitor")
async def visitor_page():
    return FileResponse(WEB_DIR / "visitor.html", media_type="text/html; charset=utf-8")


@app.get("/agent")
async def agent_page():
    return FileResponse(WEB_DIR / "agent.html", media_type="text/html; charset=utf-8")


@app.get("/admin")
async def admin_page():
    return FileResponse(WEB_DIR / "admin.html", media_type="text/html; charset=utf-8")


@app.get("/widget.js")
async def widget_js():
    return FileResponse(
        WEB_DIR / "widget.js",
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


config.ensure_dirs()
app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")
app.mount("/uploads", StaticFiles(directory=config.UPLOAD_DIR), name="uploads")
