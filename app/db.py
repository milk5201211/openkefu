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
"""

DEFAULT_SETTINGS = {
    "site_name": "OpenKefu 在线客服",
    "welcome_message": "您好，欢迎咨询。请描述您的问题，我们会尽快为您解答。",
    "offline_message": "当前客服不在线，您可以先留言，我们上线后会第一时间回复您。",
    "work_hours": "09:00-18:00",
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
    agent = pick_idle_agent() if get_setting("auto_assign", "1") == "1" else None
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
) -> list[dict]:
    where = ["1 = 1"]
    params: list[Any] = []
    if status in ("queued", "active", "closed"):
        where.append("c.status = ?")
        params.append(status)
    if agent_id:
        where.append("c.agent_id = ?")
        params.append(agent_id)
    if keyword.strip():
        where.append("(v.name LIKE ? OR c.id = ?)")
        like = f"%{keyword.strip()}%"
        params.extend([like, int(keyword) if keyword.isdigit() else -1])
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
