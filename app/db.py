"""SQLite persistence layer.

One small module, plain SQL, no ORM. Every helper returns plain dicts so the API
layer stays thin and the schema remains readable for people forking the project.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Iterable

from . import auth, config

_write_lock = threading.RLock()
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'agent',      -- admin | agent
    status        TEXT NOT NULL DEFAULT 'offline',    -- online | busy | offline
    color         TEXT NOT NULL DEFAULT '#2563eb',
    created_at    INTEGER NOT NULL,
    last_seen_at  INTEGER
);

CREATE TABLE IF NOT EXISTS visitors (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token       TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    ip          TEXT,
    ua          TEXT,
    referer     TEXT,
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    visitor_id      INTEGER NOT NULL REFERENCES visitors(id) ON DELETE CASCADE,
    agent_id        INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    status          TEXT NOT NULL DEFAULT 'queued',   -- queued | active | closed
    source          TEXT,
    created_at      INTEGER NOT NULL,
    accepted_at     INTEGER,
    closed_at       INTEGER,
    last_message_at INTEGER NOT NULL,
    unread_agent    INTEGER NOT NULL DEFAULT 0,
    unread_visitor  INTEGER NOT NULL DEFAULT 0,
    rating          INTEGER,
    rating_comment  TEXT
);
CREATE INDEX IF NOT EXISTS idx_conv_status ON conversations(status, last_message_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_visitor ON conversations(visitor_id);

CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sender_type     TEXT NOT NULL,                    -- visitor | agent | bot | system
    sender_id       INTEGER,
    sender_name     TEXT,
    kind            TEXT NOT NULL DEFAULT 'text',     -- text | image | system
    content         TEXT NOT NULL,
    client_msg_id   TEXT,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quick_replies (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    title    TEXT NOT NULL,
    content  TEXT NOT NULL,
    agent_id INTEGER REFERENCES agents(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS auto_replies (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword    TEXT NOT NULL,
    match_type TEXT NOT NULL DEFAULT 'contains',       -- contains | exact
    reply      TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS leads (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    visitor_id      INTEGER REFERENCES visitors(id) ON DELETE SET NULL,
    name            TEXT NOT NULL,
    contact         TEXT NOT NULL,
    content         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'new',       -- new | handled
    followup_note   TEXT NOT NULL DEFAULT '',
    handled_by      INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    handled_at      INTEGER,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id   INTEGER,
    actor      TEXT,
    action     TEXT NOT NULL,
    target     TEXT,
    detail     TEXT,
    ip         TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_logs(created_at DESC);

CREATE TABLE IF NOT EXISTS wecom_bots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    name                TEXT NOT NULL,
    token               TEXT NOT NULL,
    aes_key             TEXT NOT NULL,
    enabled             INTEGER NOT NULL DEFAULT 1,
    auto_reply_enabled  INTEGER NOT NULL DEFAULT 1,
    fallback_message    TEXT NOT NULL DEFAULT '已收到您的问题，客服将尽快接入。',
    welcome_message     TEXT NOT NULL DEFAULT '',
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS wecom_identities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id      INTEGER NOT NULL REFERENCES wecom_bots(id) ON DELETE CASCADE,
    external_id TEXT NOT NULL,
    chat_id     TEXT NOT NULL DEFAULT '',
    visitor_id  INTEGER NOT NULL REFERENCES visitors(id) ON DELETE CASCADE,
    created_at  INTEGER NOT NULL,
    UNIQUE(bot_id, external_id, chat_id)
);

CREATE TABLE IF NOT EXISTS wecom_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id          INTEGER NOT NULL REFERENCES wecom_bots(id) ON DELETE CASCADE,
    msg_id          TEXT NOT NULL,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    response_url    TEXT NOT NULL DEFAULT '',
    chat_id         TEXT NOT NULL DEFAULT '',
    external_id     TEXT NOT NULL DEFAULT '',
    msg_type        TEXT NOT NULL DEFAULT '',
    stream_id       TEXT NOT NULL DEFAULT '',
    reply_json      TEXT,
    created_at      INTEGER NOT NULL,
    UNIQUE(bot_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_wecom_msg_conv ON wecom_messages(conversation_id, id DESC);
"""

# 轻量迁移：SQLite 的 ALTER TABLE ADD COLUMN 只能在缺列时执行。
MIGRATIONS = [
    ("conversations", "note", "TEXT"),
    ("leads", "followup_note", "TEXT NOT NULL DEFAULT ''"),
    ("leads", "handled_by", "INTEGER"),
    ("leads", "handled_at", "INTEGER"),
    ("messages", "delivery_status", "TEXT NOT NULL DEFAULT 'not_required'"),
    ("messages", "delivery_error", "TEXT NOT NULL DEFAULT ''"),
]

DEFAULT_SETTINGS = {
    "site_name": "OpenKefu 在线客服",
    "welcome_message": "您好，欢迎咨询。请描述您的问题，我们会尽快为您解答。",
    "offline_message": "当前客服不在线，您可以先留言，我们上线后会第一时间回复您。",
    # 留空表示 7×24 小时接待；填 "09:00-18:00" 则仅在该时段自动分配坐席
    "work_hours": "",
    "auto_assign": "1",
    "bot_name": "智能助手",
    "auto_reply_enabled": "1",
    "accent_color": "#2563eb",
}

PALETTE = ["#2563eb", "#0d9488", "#7c3aed", "#db2777", "#ea580c", "#0891b2"]


# --------------------------------------------------------------------------- #
# connection helpers
# --------------------------------------------------------------------------- #
def connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        config.ensure_dirs()
        conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


def q(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    cur = connect().execute(sql, tuple(params))
    return [dict(r) for r in cur.fetchall()]


def q1(sql: str, params: Iterable[Any] = ()) -> dict | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    with _write_lock:
        conn = connect()
        cur = conn.execute(sql, tuple(params))
        conn.commit()
        return cur.lastrowid or cur.rowcount


def now() -> int:
    return int(time.time())


# --------------------------------------------------------------------------- #
# bootstrap
# --------------------------------------------------------------------------- #
def init_db() -> None:
    config.ensure_dirs()
    with _write_lock:
        conn = connect()
        conn.executescript(SCHEMA)
        for table, column, ddl in MIGRATIONS:
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        conn.commit()

    for key, value in DEFAULT_SETTINGS.items():
        if get_setting(key) is None:
            set_setting(key, value)

    if not q1("SELECT id FROM agents LIMIT 1"):
        create_agent(
            config.SEED_ADMIN_USER, config.SEED_ADMIN_PASSWORD, "管理员", "admin"
        )
        create_agent(
            config.SEED_AGENT_USER, config.SEED_AGENT_PASSWORD, "客服小唯", "agent"
        )
        if not config.QUIET_SEED:
            print(
                "[openkefu] 初始账号：管理员 "
                f"{config.SEED_ADMIN_USER}/{config.SEED_ADMIN_PASSWORD}，"
                f"客服 {config.SEED_AGENT_USER}/{config.SEED_AGENT_PASSWORD}"
            )

    if not q1("SELECT id FROM quick_replies LIMIT 1"):
        for title, content in [
            ("问候语", "您好，很高兴为您服务，请问有什么可以帮您？"),
            ("稍等", "请稍等，正在为您查询，马上就好～"),
            ("结束语", "感谢您的咨询，祝您生活愉快！如还有问题随时联系我们。"),
        ]:
            execute(
                "INSERT INTO quick_replies(title, content, agent_id, created_at) VALUES(?,?,NULL,?)",
                (title, content, now()),
            )

    if not q1("SELECT id FROM auto_replies LIMIT 1"):
        for keyword, reply in [
            ("你好", "您好～我是智能助手，正在为您转接人工客服，您也可以先描述问题。"),
            ("人工", "已为您优先转接人工客服，请稍候。"),
            ("价格", "关于价格与套餐，您可以留下联系方式，专属顾问会尽快与您联系。"),
            ("发票", "支持开具增值税普通发票与专用发票，请提供抬头与税号。"),
        ]:
            execute(
                "INSERT INTO auto_replies(keyword, match_type, reply, enabled, created_at)"
                " VALUES(?,?,?,1,?)",
                (keyword, "contains", reply, now()),
            )


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
def get_setting(key: str, default: str | None = None) -> str | None:
    row = q1("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    execute(
        "INSERT INTO settings(key, value) VALUES(?,?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def all_settings() -> dict[str, str]:
    return {r["key"]: r["value"] for r in q("SELECT key, value FROM settings")}


# --------------------------------------------------------------------------- #
# WeCom intelligent bot channels
# --------------------------------------------------------------------------- #
def list_wecom_bots() -> list[dict]:
    return q("SELECT * FROM wecom_bots ORDER BY id")


def get_wecom_bot(bot_id: int) -> dict | None:
    return q1("SELECT * FROM wecom_bots WHERE id = ?", (bot_id,))


def create_wecom_bot(
    name: str,
    token: str,
    aes_key: str,
    enabled: bool = True,
    auto_reply_enabled: bool = True,
    fallback_message: str = "已收到您的问题，客服将尽快接入。",
    welcome_message: str = "",
) -> dict:
    ts = now()
    bot_id = execute(
        "INSERT INTO wecom_bots(name, token, aes_key, enabled, auto_reply_enabled,"
        " fallback_message, welcome_message, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            name, token, aes_key, int(enabled), int(auto_reply_enabled),
            fallback_message, welcome_message, ts, ts,
        ),
    )
    return get_wecom_bot(bot_id)  # type: ignore[return-value]


def update_wecom_bot(bot_id: int, **fields: Any) -> dict | None:
    allowed = {
        "name", "token", "aes_key", "enabled", "auto_reply_enabled",
        "fallback_message", "welcome_message",
    }
    clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not clean:
        return get_wecom_bot(bot_id)
    clean["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in clean)
    execute(f"UPDATE wecom_bots SET {sets} WHERE id = ?", (*clean.values(), bot_id))
    return get_wecom_bot(bot_id)


def delete_wecom_bot(bot_id: int) -> None:
    execute("DELETE FROM wecom_bots WHERE id = ?", (bot_id,))


def get_wecom_identity(bot_id: int, external_id: str, chat_id: str = "") -> dict | None:
    return q1(
        "SELECT * FROM wecom_identities WHERE bot_id = ? AND external_id = ? AND chat_id = ?",
        (bot_id, external_id, chat_id),
    )


def ensure_wecom_identity(
    bot_id: int, external_id: str, chat_id: str, display_name: str = ""
) -> dict:
    row = get_wecom_identity(bot_id, external_id, chat_id)
    if row:
        return row
    visitor = create_visitor(None, "WeCom Intelligent Bot", "wecom")
    label = display_name.strip() or external_id
    execute("UPDATE visitors SET name = ? WHERE id = ?", (f"企微 · {label}"[:80], visitor["id"]))
    identity_id = execute(
        "INSERT INTO wecom_identities(bot_id, external_id, chat_id, visitor_id, created_at)"
        " VALUES(?,?,?,?,?)",
        (bot_id, external_id, chat_id, visitor["id"], now()),
    )
    return q1("SELECT * FROM wecom_identities WHERE id = ?", (identity_id,))  # type: ignore[return-value]


def get_wecom_message(bot_id: int, msg_id: str) -> dict | None:
    return q1(
        "SELECT * FROM wecom_messages WHERE bot_id = ? AND msg_id = ?",
        (bot_id, msg_id),
    )


def create_wecom_message(
    bot_id: int,
    msg_id: str,
    conversation_id: int,
    response_url: str = "",
    chat_id: str = "",
    external_id: str = "",
    msg_type: str = "",
    stream_id: str = "",
) -> dict | None:
    existing = get_wecom_message(bot_id, msg_id)
    if existing:
        return existing
    try:
        record_id = execute(
            "INSERT INTO wecom_messages(bot_id, msg_id, conversation_id, response_url,"
            " chat_id, external_id, msg_type, stream_id, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                bot_id, msg_id, conversation_id, response_url, chat_id,
                external_id, msg_type, stream_id, now(),
            ),
        )
    except sqlite3.IntegrityError:
        return get_wecom_message(bot_id, msg_id)
    return q1("SELECT * FROM wecom_messages WHERE id = ?", (record_id,))


def set_wecom_reply(bot_id: int, msg_id: str, reply_json: str, stream_id: str = "") -> None:
    if stream_id:
        execute(
            "UPDATE wecom_messages SET reply_json = ?, stream_id = ? WHERE bot_id = ? AND msg_id = ?",
            (reply_json, stream_id, bot_id, msg_id),
        )
    else:
        execute(
            "UPDATE wecom_messages SET reply_json = ? WHERE bot_id = ? AND msg_id = ?",
            (reply_json, bot_id, msg_id),
        )


def latest_wecom_response_url(conversation_id: int) -> str:
    row = q1(
        "SELECT response_url FROM wecom_messages WHERE conversation_id = ?"
        " AND response_url <> '' ORDER BY id DESC LIMIT 1",
        (conversation_id,),
    )
    return row["response_url"] if row else ""


def set_message_delivery(message_id: int, status: str, error: str = "") -> None:
    execute(
        "UPDATE messages SET delivery_status = ?, delivery_error = ? WHERE id = ?",
        (status, error[:500], message_id),
    )


# --------------------------------------------------------------------------- #
# agents
# --------------------------------------------------------------------------- #
def create_agent(
    username: str, password: str, display_name: str, role: str = "agent"
) -> int:
    color = PALETTE[now() % len(PALETTE)]
    return execute(
        "INSERT INTO agents(username, password_hash, display_name, role, status, color, created_at)"
        " VALUES(?,?,?,?,'offline',?,?)",
        (username, auth.hash_password(password), display_name, role, color, now()),
    )


def get_agent(agent_id: int) -> dict | None:
    return q1("SELECT * FROM agents WHERE id = ?", (agent_id,))


def get_agent_by_username(username: str) -> dict | None:
    return q1("SELECT * FROM agents WHERE username = ?", (username,))


def list_agents() -> list[dict]:
    return q(
        "SELECT a.*,"
        " (SELECT COUNT(*) FROM conversations c WHERE c.agent_id = a.id AND c.status = 'active')"
        " AS active_count"
        " FROM agents a ORDER BY a.id"
    )


def update_agent(agent_id: int, **fields: Any) -> None:
    allowed = {"display_name", "role", "status", "color", "password_hash"}
    clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not clean:
        return
    sets = ", ".join(f"{k} = ?" for k in clean)
    execute(f"UPDATE agents SET {sets} WHERE id = ?", (*clean.values(), agent_id))


def delete_agent(agent_id: int) -> None:
    execute("UPDATE conversations SET agent_id = NULL, status = 'queued'"
            " WHERE agent_id = ? AND status = 'active'", (agent_id,))
    execute("DELETE FROM agents WHERE id = ?", (agent_id,))


def agent_online(agent_id: int) -> bool:
    row = get_agent(agent_id)
    return bool(row and row["status"] in ("online", "busy"))


def pick_idle_agent() -> dict | None:
    rows = q(
        "SELECT a.*, (SELECT COUNT(*) FROM conversations c"
        " WHERE c.agent_id = a.id AND c.status = 'active') AS load"
        " FROM agents a WHERE a.status = 'online'"
        " ORDER BY (a.role = 'agent') DESC, load ASC, a.last_seen_at DESC"
    )
    return rows[0] if rows else None


# --------------------------------------------------------------------------- #
# visitors & conversations
# --------------------------------------------------------------------------- #
def create_visitor(ip: str | None, ua: str | None, referer: str | None) -> dict:
    token = auth._b64e(__import__("secrets").token_bytes(24))
    name = "访客 " + token[-4:].upper()
    vid = execute(
        "INSERT INTO visitors(token, name, ip, ua, referer, first_seen, last_seen)"
        " VALUES(?,?,?,?,?,?,?)",
        (token, name, ip, ua, referer, now(), now()),
    )
    return get_visitor(vid)  # type: ignore[return-value]


def get_visitor(visitor_id: int) -> dict | None:
    return q1("SELECT * FROM visitors WHERE id = ?", (visitor_id,))


def get_visitor_by_token(token: str) -> dict | None:
    return q1("SELECT * FROM visitors WHERE token = ?", (token,))


def touch_visitor(visitor_id: int) -> None:
    execute("UPDATE visitors SET last_seen = ? WHERE id = ?", (now(), visitor_id))


def open_conversation(visitor_id: int, source: str = "") -> dict:
    row = q1(
        "SELECT * FROM conversations WHERE visitor_id = ?"
        " AND status IN ('queued','active') ORDER BY id DESC LIMIT 1",
        (visitor_id,),
    )
    if row:
        return row

    ts = now()
    agent = (
        pick_idle_agent()
        if get_setting("auto_assign", "1") == "1" and within_work_hours()
        else None
    )
    cid = execute(
        "INSERT INTO conversations(visitor_id, agent_id, status, source, created_at,"
        " accepted_at, last_message_at) VALUES(?,?,?,?,?,?,?)",
        (
            visitor_id,
            agent["id"] if agent else None,
            "active" if agent else "queued",
            source,
            ts,
            ts if agent else None,
            ts,
        ),
    )
    return get_conversation(cid)  # type: ignore[return-value]


def get_conversation(cid: int) -> dict | None:
    return q1("SELECT * FROM conversations WHERE id = ?", (cid,))


def conversation_detail(cid: int) -> dict | None:
    return q1(
        "SELECT c.*, v.name AS visitor_name, v.ip AS visitor_ip, v.ua AS visitor_ua,"
        " v.referer AS visitor_referer, v.first_seen AS visitor_first_seen,"
        " a.display_name AS agent_name, a.color AS agent_color"
        " FROM conversations c"
        " JOIN visitors v ON v.id = c.visitor_id"
        " LEFT JOIN agents a ON a.id = c.agent_id"
        " WHERE c.id = ?",
        (cid,),
    )


def list_conversations(
    status: str | None = None,
    agent_id: int | None = None,
    keyword: str = "",
    limit: int = 50,
    offset: int = 0,
    visible_to: int | None = None,
    unread_only: bool = False,
) -> list[dict]:
    """List conversations.

    ``visible_to`` restricts the result to what a normal agent may handle: the
    queue (unassigned) plus conversations assigned to that agent. Admins pass
    ``None`` and see everything.
    """
    where = ["1 = 1"]
    params: list[Any] = []
    if status in ("queued", "active", "closed"):
        where.append("c.status = ?")
        params.append(status)
    if agent_id:
        where.append("c.agent_id = ?")
        params.append(agent_id)
    if visible_to:
        where.append("(c.agent_id IS NULL OR c.agent_id = ?)")
        params.append(visible_to)
    if unread_only:
        where.append("c.unread_agent > 0")
    if keyword.strip():
        like = f"%{keyword.strip()}%"
        where.append(
            "(v.name LIKE ? OR c.id = ? OR EXISTS (SELECT 1 FROM messages m"
            " WHERE m.conversation_id = c.id AND m.content LIKE ?))"
        )
        params.extend([like, int(keyword) if keyword.isdigit() else -1, like])
    sql = (
        "SELECT c.*, v.name AS visitor_name, a.display_name AS agent_name,"
        " a.color AS agent_color,"
        " (SELECT content FROM messages m WHERE m.conversation_id = c.id"
        "  ORDER BY m.id DESC LIMIT 1) AS last_message,"
        " (SELECT kind FROM messages m WHERE m.conversation_id = c.id"
        "  ORDER BY m.id DESC LIMIT 1) AS last_kind,"
        " (SELECT sender_type FROM messages m WHERE m.conversation_id = c.id"
        "  ORDER BY m.id DESC LIMIT 1) AS last_sender"
        " FROM conversations c JOIN visitors v ON v.id = c.visitor_id"
        " LEFT JOIN agents a ON a.id = c.agent_id"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY c.last_message_at DESC LIMIT ? OFFSET ?"
    )
    return q(sql, (*params, limit, offset))


def set_conversation_note(cid: int, note: str) -> dict | None:
    execute("UPDATE conversations SET note = ? WHERE id = ?", (note[:1000], cid))
    return conversation_detail(cid)


def search_messages(keyword: str, limit: int = 60) -> list[dict]:
    like = f"%{keyword.strip()}%"
    return q(
        "SELECT m.id, m.conversation_id, m.sender_type, m.sender_name, m.kind,"
        " m.content, m.created_at, v.name AS visitor_name, c.status AS conv_status"
        " FROM messages m"
        " JOIN conversations c ON c.id = m.conversation_id"
        " JOIN visitors v ON v.id = c.visitor_id"
        " WHERE m.content LIKE ? ORDER BY m.id DESC LIMIT ?",
        (like, limit),
    )


def accept_conversation(cid: int, agent_id: int) -> dict | None:
    execute(
        "UPDATE conversations SET agent_id = ?, status = 'active',"
        " accepted_at = COALESCE(accepted_at, ?), unread_agent = 0 WHERE id = ?",
        (agent_id, now(), cid),
    )
    return conversation_detail(cid)


def transfer_conversation(cid: int, agent_id: int) -> dict | None:
    execute(
        "UPDATE conversations SET agent_id = ?, status = 'active',"
        " accepted_at = COALESCE(accepted_at, ?) WHERE id = ?",
        (agent_id, now(), cid),
    )
    return conversation_detail(cid)


def close_conversation(cid: int) -> dict | None:
    execute(
        "UPDATE conversations SET status = 'closed', closed_at = ? WHERE id = ?",
        (now(), cid),
    )
    return conversation_detail(cid)


def mark_read(cid: int, side: str) -> None:
    col = "unread_agent" if side == "agent" else "unread_visitor"
    execute(f"UPDATE conversations SET {col} = 0 WHERE id = ?", (cid,))


def rate_conversation(cid: int, score: int, comment: str) -> None:
    execute(
        "UPDATE conversations SET rating = ?, rating_comment = ? WHERE id = ?",
        (max(1, min(5, score)), comment[:500], cid),
    )


# --------------------------------------------------------------------------- #
# messages
# --------------------------------------------------------------------------- #
def add_message(
    cid: int,
    sender_type: str,
    content: str,
    sender_id: int | None = None,
    sender_name: str | None = None,
    kind: str = "text",
    client_msg_id: str | None = None,
) -> dict:
    ts = now()
    mid = execute(
        "INSERT INTO messages(conversation_id, sender_type, sender_id, sender_name,"
        " kind, content, client_msg_id, created_at) VALUES(?,?,?,?,?,?,?,?)",
        (cid, sender_type, sender_id, sender_name, kind, content, client_msg_id, ts),
    )
    if sender_type == "visitor":
        execute(
            "UPDATE conversations SET last_message_at = ?, unread_agent = unread_agent + 1"
            " WHERE id = ?",
            (ts, cid),
        )
    elif sender_type == "agent":
        execute(
            "UPDATE conversations SET last_message_at = ?, unread_visitor = unread_visitor + 1"
            " WHERE id = ?",
            (ts, cid),
        )
    else:
        execute("UPDATE conversations SET last_message_at = ? WHERE id = ?", (ts, cid))
    return q1("SELECT * FROM messages WHERE id = ?", (mid,))  # type: ignore[return-value]


def list_messages(cid: int, after_id: int = 0, limit: int = 200) -> list[dict]:
    return q(
        "SELECT * FROM messages WHERE conversation_id = ? AND id > ?"
        " ORDER BY id ASC LIMIT ?",
        (cid, after_id, limit),
    )


# --------------------------------------------------------------------------- #
# quick replies & auto replies
# --------------------------------------------------------------------------- #
def list_quick_replies(agent_id: int | None) -> list[dict]:
    return q(
        "SELECT * FROM quick_replies WHERE agent_id IS NULL OR agent_id = ? ORDER BY id",
        (agent_id,),
    )


def add_quick_reply(title: str, content: str, agent_id: int | None) -> int:
    return execute(
        "INSERT INTO quick_replies(title, content, agent_id, created_at) VALUES(?,?,?,?)",
        (title, content, agent_id, now()),
    )


def delete_quick_reply(reply_id: int) -> None:
    execute("DELETE FROM quick_replies WHERE id = ?", (reply_id,))


def get_quick_reply(reply_id: int) -> dict | None:
    return q1(
        "SELECT q.*, a.display_name AS owner_name FROM quick_replies q"
        " LEFT JOIN agents a ON a.id = q.agent_id WHERE q.id = ?",
        (reply_id,),
    )


def list_auto_replies() -> list[dict]:
    return q("SELECT * FROM auto_replies ORDER BY id")


def match_auto_reply(text: str) -> dict | None:
    low = text.strip().lower()
    for rule in q("SELECT * FROM auto_replies WHERE enabled = 1 ORDER BY id"):
        keyword = rule["keyword"].strip().lower()
        if not keyword:
            continue
        if rule["match_type"] == "exact" and low == keyword:
            return rule
        if rule["match_type"] == "contains" and keyword in low:
            return rule
    return None


# --------------------------------------------------------------------------- #
# statistics
# --------------------------------------------------------------------------- #
def stats_overview(days: int = 7) -> dict:
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_ts = int(midnight.timestamp())

    today_conversations = q1(
        "SELECT COUNT(*) AS n FROM conversations WHERE created_at >= ?", (today_ts,)
    )["n"]
    today_messages = q1(
        "SELECT COUNT(*) AS n FROM messages WHERE created_at >= ?", (today_ts,)
    )["n"]
    open_now = q1(
        "SELECT COUNT(*) AS n FROM conversations WHERE status IN ('queued','active')"
    )["n"]
    queued_now = q1(
        "SELECT COUNT(*) AS n FROM conversations WHERE status = 'queued'"
    )["n"]
    online_agents = q1(
        "SELECT COUNT(*) AS n FROM agents WHERE status IN ('online','busy')"
    )["n"]
    rating = q1(
        "SELECT AVG(rating) AS avg_rating, COUNT(rating) AS n"
        " FROM conversations WHERE rating IS NOT NULL"
    )

    # First response = first agent/bot message minus the visitor's first message.
    rows = q(
        "SELECT c.id,"
        " (SELECT MIN(m.created_at) FROM messages m WHERE m.conversation_id = c.id"
        "  AND m.sender_type = 'visitor') AS first_visitor,"
        " (SELECT MIN(m.created_at) FROM messages m WHERE m.conversation_id = c.id"
        "  AND m.sender_type IN ('agent','bot')) AS first_reply"
        " FROM conversations c WHERE c.created_at >= ?",
        (today_ts - days * 86400,),
    )
    deltas = [
        r["first_reply"] - r["first_visitor"]
        for r in rows
        if r["first_visitor"] and r["first_reply"] and r["first_reply"] >= r["first_visitor"]
    ]
    avg_first_response = round(sum(deltas) / len(deltas)) if deltas else 0

    trend = []
    for i in range(days - 1, -1, -1):
        start = midnight - timedelta(days=i)
        end = start + timedelta(days=1)
        n = q1(
            "SELECT COUNT(*) AS n FROM conversations WHERE created_at >= ? AND created_at < ?",
            (int(start.timestamp()), int(end.timestamp())),
        )["n"]
        m = q1(
            "SELECT COUNT(*) AS n FROM messages WHERE created_at >= ? AND created_at < ?",
            (int(start.timestamp()), int(end.timestamp())),
        )["n"]
        trend.append({"date": start.strftime("%m-%d"), "conversations": n, "messages": m})

    return {
        "today_conversations": today_conversations,
        "today_messages": today_messages,
        "open_now": open_now,
        "queued_now": queued_now,
        "online_agents": online_agents,
        "avg_rating": round(rating["avg_rating"], 2) if rating["avg_rating"] else 0,
        "rating_count": rating["n"],
        "avg_first_response": avg_first_response,
        "trend": trend,
    }


def agent_performance(days: int = 7) -> list[dict]:
    """Per-agent workload, response speed and rating over the last N days."""
    since = now() - days * 86400
    rows = q(
        "SELECT a.id, a.display_name, a.username, a.color, a.role, a.status,"
        " (SELECT COUNT(*) FROM conversations c WHERE c.agent_id = a.id"
        "  AND c.created_at >= ?) AS conversations,"
        " (SELECT COUNT(*) FROM conversations c WHERE c.agent_id = a.id"
        "  AND c.closed_at >= ?) AS closed,"
        " (SELECT COUNT(*) FROM messages m WHERE m.sender_id = a.id"
        "  AND m.sender_type = 'agent' AND m.created_at >= ?) AS messages,"
        " (SELECT AVG(c.rating) FROM conversations c WHERE c.agent_id = a.id"
        "  AND c.rating IS NOT NULL AND c.created_at >= ?) AS avg_rating,"
        " (SELECT COUNT(*) FROM conversations c WHERE c.agent_id = a.id"
        "  AND c.rating IS NOT NULL AND c.created_at >= ?) AS rating_count"
        " FROM agents a ORDER BY messages DESC",
        (since, since, since, since, since),
    )
    # First response per conversation, averaged per agent.
    detail = q(
        "SELECT c.agent_id, c.id,"
        " (SELECT MIN(m.created_at) FROM messages m WHERE m.conversation_id = c.id"
        "  AND m.sender_type = 'visitor') AS first_visitor,"
        " (SELECT MIN(m.created_at) FROM messages m WHERE m.conversation_id = c.id"
        "  AND m.sender_type = 'agent' AND m.sender_id = c.agent_id) AS first_agent"
        " FROM conversations c WHERE c.agent_id IS NOT NULL AND c.created_at >= ?",
        (since,),
    )
    buckets: dict[int, list[int]] = {}
    for r in detail:
        if r["first_visitor"] and r["first_agent"] and r["first_agent"] >= r["first_visitor"]:
            buckets.setdefault(r["agent_id"], []).append(r["first_agent"] - r["first_visitor"])
    for row in rows:
        deltas = buckets.get(row["id"], [])
        # None 表示样本不足；0 表示确实在 1 秒内响应，两者要区分
        row["avg_first_response"] = round(sum(deltas) / len(deltas)) if deltas else None
        row["response_samples"] = len(deltas)
        row["avg_rating"] = round(row["avg_rating"], 2) if row["avg_rating"] else 0
    return rows


def rating_breakdown(days: int = 30, limit: int = 50) -> dict:
    since = now() - days * 86400
    dist = {str(i): 0 for i in range(1, 6)}
    for r in q(
        "SELECT rating, COUNT(*) AS n FROM conversations"
        " WHERE rating IS NOT NULL AND created_at >= ? GROUP BY rating",
        (since,),
    ):
        if r["rating"]:
            dist[str(r["rating"])] = r["n"]
    recent = q(
        "SELECT c.id, c.rating, c.rating_comment, c.closed_at, c.created_at,"
        " v.name AS visitor_name, a.display_name AS agent_name"
        " FROM conversations c JOIN visitors v ON v.id = c.visitor_id"
        " LEFT JOIN agents a ON a.id = c.agent_id"
        " WHERE c.rating IS NOT NULL AND c.created_at >= ?"
        " ORDER BY c.id DESC LIMIT ?",
        (since, limit),
    )
    total = sum(dist.values())
    avg = q1(
        "SELECT AVG(rating) AS v FROM conversations"
        " WHERE rating IS NOT NULL AND created_at >= ?",
        (since,),
    )["v"]
    return {
        "distribution": dist,
        "total": total,
        "avg": round(avg, 2) if avg else 0,
        "recent": recent,
    }


# --------------------------------------------------------------------------- #
# offline leads
# --------------------------------------------------------------------------- #
def create_lead(
    name: str, contact: str, content: str,
    conversation_id: int | None = None, visitor_id: int | None = None,
) -> dict:
    lid = execute(
        "INSERT INTO leads(conversation_id, visitor_id, name, contact, content, status, created_at)"
        " VALUES(?,?,?,?,?,'new',?)",
        (conversation_id, visitor_id, name[:64], contact[:120], content[:2000], now()),
    )
    return q1("SELECT * FROM leads WHERE id = ?", (lid,))  # type: ignore[return-value]


def list_leads(status: str | None = None, limit: int = 100) -> list[dict]:
    where, params = "1 = 1", []
    if status in ("new", "handled"):
        where = "l.status = ?"
        params.append(status)
    return q(
        "SELECT l.*, v.name AS visitor_name, a.display_name AS handled_by_name FROM leads l"
        " LEFT JOIN visitors v ON v.id = l.visitor_id"
        " LEFT JOIN agents a ON a.id = l.handled_by"
        f" WHERE {where} ORDER BY l.id DESC LIMIT ?",
        (*params, limit),
    )


def mark_lead(lead_id: int, status: str, note: str = "", agent_id: int | None = None) -> None:
    handled_at = now() if status == "handled" else None
    execute(
        "UPDATE leads SET status = ?, followup_note = ?, handled_by = ?, handled_at = ?"
        " WHERE id = ?",
        (status, note[:2000], agent_id if status == "handled" else None, handled_at, lead_id),
    )


# --------------------------------------------------------------------------- #
# audit log
# --------------------------------------------------------------------------- #
def audit(
    action: str, actor: dict | None = None, target: str = "",
    detail: str = "", ip: str = "",
) -> None:
    execute(
        "INSERT INTO audit_logs(agent_id, actor, action, target, detail, ip, created_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            actor["id"] if actor else None,
            actor["username"] if actor else "system",
            action,
            target[:200],
            detail[:500],
            ip[:64],
            now(),
        ),
    )


def list_audit(limit: int = 100, action: str = "") -> list[dict]:
    if action:
        return q(
            "SELECT * FROM audit_logs WHERE action = ? ORDER BY id DESC LIMIT ?",
            (action, limit),
        )
    return q("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,))


# --------------------------------------------------------------------------- #
# work hours
# --------------------------------------------------------------------------- #
def parse_work_hours(text: str) -> tuple[int, int] | None:
    """Parse ``09:00-18:00`` into minutes since midnight."""
    try:
        start, end = str(text).replace(" ", "").split("-")
        sh, sm = start.split(":")
        eh, em = end.split(":")
        s = int(sh) * 60 + int(sm)
        e = int(eh) * 60 + int(em)
        if 0 <= s < 1440 and 0 <= e <= 1440:
            return (s, e)
    except (ValueError, AttributeError):
        return None
    return None


def within_work_hours(text: str | None = None) -> bool:
    window = parse_work_hours(text if text is not None else (get_setting("work_hours", "") or ""))
    if not window:
        return True  # unparsable → do not block
    start, end = window
    if start == end:
        return True  # 24h
    current = datetime.now()
    minutes = current.hour * 60 + current.minute
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end  # overnight window


def online_agent_rows() -> list[dict]:
    return q(
        "SELECT a.*, (SELECT COUNT(*) FROM conversations c"
        " WHERE c.agent_id = a.id AND c.status = 'active') AS active_count"
        " FROM agents a WHERE a.status IN ('online','busy')"
        " ORDER BY active_count ASC, a.id"
    )
