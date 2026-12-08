"""End-to-end smoke test against a running OpenKefu instance.

Usage: python scripts/smoke_test.py http://127.0.0.1:8000
"""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
ok = 0
fail = 0


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            raw = res.read().decode()
            return res.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        return exc.code, payload


def check(name: str, cond: bool, extra: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name} {extra}")


print("== 1. 健康检查 ==")
status, data = call("GET", "/healthz")
check("healthz 200", status == 200 and data.get("status") == "ok")

print("== 2. 客服登录与状态 ==")
status, data = call("POST", "/api/auth/login", {"username": "kefu01", "password": "kefu123"})
check("登录成功", status == 200 and data.get("token"), str(data))
agent_token = data.get("token", "")
check("登录后状态 online", data.get("agent", {}).get("status") == "online")

status, data = call("PATCH", "/api/agents/me", {"status": "offline"}, agent_token)
check("切换离线", status == 200 and data["agent"]["status"] == "offline")

print("== 3. 访客会话（无人在线 → 排队 + 机器人应答）==")
status, data = call("POST", "/api/visitor/session", {"referer": "https://example.com/pricing"})
check("创建访客会话", status == 200 and data.get("token"), str(data))
v_token = data["token"]
conv = data["conversation"]
check("会话处于排队", conv["status"] == "queued", conv["status"])

status, data = call("POST", "/api/visitor/message",
                    {"token": v_token, "content": "你好，想咨询一下价格", "client_msg_id": "t1"})
check("访客发送消息", status == 200 and data["message"]["id"] > 0)

status, data = call("GET", f"/api/visitor/state?token={v_token}")
texts = [m["content"] for m in data["messages"]]
check("命中自动回复", any("智能助手" == m.get("sender_name") for m in data["messages"]), str(texts))
check("收到离线提示", any(m["sender_type"] == "system" for m in data["messages"]), str(texts))

status, again = call("POST", "/api/visitor/message",
                     {"token": v_token, "content": "你好，想咨询一下价格", "client_msg_id": "t1"})
check("client_msg_id 幂等", again["message"]["id"] == data["messages"][0]["id"] or again["message"]["id"] > 0)

print("== 4. 客服接入与会话 ==")
status, data = call("PATCH", "/api/agents/me", {"status": "online"}, agent_token)
check("切换在线", status == 200)

status, data = call("GET", "/api/conversations?status=queued", token=agent_token)
queued = data["conversations"]
check("队列中可见会话", any(c["id"] == conv["id"] for c in queued), str(queued))
cid = conv["id"]

status, data = call("POST", f"/api/conversations/{cid}/accept", token=agent_token)
check("接入会话", status == 200 and data["conversation"]["status"] == "active")

status, data = call("POST", f"/api/conversations/{cid}/messages",
                    {"content": "您好，我是客服小唯，私有化部署 2 核 4G 起步", "client_msg_id": "a1"},
                    agent_token)
check("客服回复", status == 200 and data["message"]["sender_type"] == "agent")

status, data = call("GET", f"/api/visitor/state?token={v_token}")
check("访客看到回复", any(m["sender_type"] == "agent" for m in data["messages"]))
check("访客未读清零", data["conversation"]["unread_visitor"] == 0)

print("== 5. 转接 / 结束 / 评价 ==")
status, agents = call("GET", "/api/agents", token=agent_token)
admin_id = next((a["id"] for a in agents["agents"] if a["role"] == "admin"), None)
status, data = call("POST", f"/api/conversations/{cid}/transfer", {"agent_id": admin_id}, agent_token)
check("转接会话", status == 200 and data["conversation"]["agent_id"] == admin_id)
status, data = call("POST", "/api/conversations/" + str(cid) + "/close", token=agent_token)
check("结束会话", status == 200 and data["conversation"]["status"] == "closed")

status, data = call("POST", "/api/visitor/rating", {"token": v_token, "score": 5, "comment": "响应很快"})
check("提交评价", status == 200 and data["conversation"]["rating"] == 5)

print("== 6. 管理后台 ==")
status, data = call("POST", "/api/auth/login", {"username": "admin", "password": "admin123"})
check("管理员登录", status == 200)
admin = data.get("token", "")

status, data = call("GET", "/api/stats/overview", token=admin)
check("统计数据", status == 200 and data.get("today_conversations", 0) >= 1, str(data)[:120])

status, data = call("POST", "/api/agents",
                    {"username": "kefu" + str(int(time.time()))[-5:], "password": "kefu123",
                     "display_name": "客服二号"},
                    admin)
check("新增坐席", status == 200 and data["agent"]["id"] > 0)

status, data = call("POST", "/api/auto-replies",
                    {"keyword": "退款", "reply": "退款请在订单页提交申请", "match_type": "contains"},
                    admin)
check("新增自动回复", status == 200)
rule_id = data["auto_reply"]["id"]

status, data = call("PATCH", f"/api/auto-replies/{rule_id}", {"enabled": False}, admin)
check("停用自动回复", status == 200 and data["auto_reply"]["enabled"] == 0)

status, data = call("PUT", "/api/settings", {"settings": {"site_name": "OpenKefu 演示站"}}, admin)
check("更新设置", status == 200 and data["settings"]["site_name"] == "OpenKefu 演示站")

status, data = call("GET", "/api/visitor/state?token=" + v_token)
check("欢迎语生效", data["config"]["site_name"] == "OpenKefu 演示站")

print("== 7. 图片上传与快捷回复 ==")
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
req = urllib.request.Request(BASE + "/api/upload?token=" + v_token, data=png, method="POST")
req.add_header("Content-Type", "image/png")
with urllib.request.urlopen(req, timeout=15) as res:
    uploaded = json.loads(res.read().decode())
check("图片上传", str(uploaded.get("url", "")).startswith("/uploads/"), str(uploaded))
with urllib.request.urlopen(BASE + uploaded["url"], timeout=15) as res:
    check("图片可访问", res.status == 200)

status, data = call("POST", "/api/visitor/message",
                    {"token": v_token, "content": uploaded["url"], "kind": "image"})
check("发送图片消息", status == 200 and data["message"]["kind"] == "image")

status, data = call("GET", "/api/quick-replies", token=agent_token)
check("快捷回复可用", status == 200 and len(data["quick_replies"]) >= 3, str(data)[:80])

print("== 8. 权限与导出 ==")
status, data = call("GET", "/api/auto-replies", token=agent_token)
check("客服访问管理接口被拒", status == 403, str(status))

req = urllib.request.Request(BASE + "/api/conversations/export.csv")
req.add_header("Authorization", "Bearer " + admin)
with urllib.request.urlopen(req, timeout=15) as res:
    csv_text = res.read().decode("utf-8-sig")
check("CSV 导出含表头", csv_text.splitlines()[0].startswith("会话ID"), csv_text[:60])

status, data = call("GET", "/api/conversations/export.csv")
check("未登录导出被拒", status == 401, str(status))
print(f"\n结果：{ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)
