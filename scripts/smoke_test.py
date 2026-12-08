"""End-to-end smoke test against a running OpenKefu instance.

Usage: python scripts/smoke_test.py http://127.0.0.1:8000

设计原则：脚本自己把环境调成确定状态（先把其他坐席置为离线），
因此可以在已有数据的实例上反复运行，不会因为“刚好有别的客服在线”而误报。
"""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
ok = 0
fail = 0


def call(method: str, path: str, body=None, token: str | None = None, raw: bool = False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            payload = res.read()
            if raw:
                return res.status, payload
            text = payload.decode()
            return res.status, (json.loads(text) if text else None)
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            return exc.code, json.loads(payload.decode())
        except (json.JSONDecodeError, UnicodeDecodeError):
            return exc.code, None


def q(value: str) -> str:
    return urllib.parse.quote(str(value))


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

print("== 2. 准备一个确定的环境（所有坐席先离线）==")
status, data = call("POST", "/api/auth/login", {"username": "admin", "password": "admin123"})
check("管理员登录", status == 200 and bool(data.get("token")), str(data)[:120])
admin = data.get("token", "")
call("PATCH", "/api/agents/me", {"status": "offline"}, admin)

status, data = call("POST", "/api/auth/login", {"username": "kefu01", "password": "kefu123"})
check("客服登录", status == 200 and bool(data.get("token")))
kefu = data.get("token", "")
call("PATCH", "/api/agents/me", {"status": "offline"}, kefu)

status, data = call("GET", "/api/public/config")
check("无人在线时 accepting=false", data.get("accepting") is False, str(data)[:120])

print("== 3. 访客会话（无人在线 → 排队 + 机器人 + 离线提示）==")
status, data = call("POST", "/api/visitor/session", {"referer": "https://example.com/pricing"})
check("创建访客会话", status == 200 and bool(data.get("token")))
v_token = data["token"]
conv = data["conversation"]
cid = conv["id"]
check("会话处于排队", conv["status"] == "queued", conv["status"])

status, data = call("POST", "/api/visitor/message",
                    {"token": v_token, "content": "你好，想咨询一下价格", "client_msg_id": "t1"})
check("访客发送消息", status == 200 and data["message"]["id"] > 0)
first_id = data["message"]["id"]

status, data = call("GET", f"/api/visitor/state?token={q(v_token)}")
names = [m.get("sender_name") for m in data["messages"]]
check("命中自动回复", "智能助手" in names, str(names))
check("收到离线提示", any(m["sender_type"] == "system" for m in data["messages"]))

status, again = call("POST", "/api/visitor/message",
                     {"token": v_token, "content": "你好，想咨询一下价格", "client_msg_id": "t1"})
check("client_msg_id 幂等", again["message"]["id"] == first_id)

print("== 4. 客服接入与消息 ==")
call("PATCH", "/api/agents/me", {"status": "online"}, kefu)
status, data = call("GET", "/api/conversations?status=queued&limit=200", token=kefu)
check("队列中可见该会话", any(c["id"] == cid for c in data["conversations"]))

status, data = call("POST", f"/api/conversations/{cid}/accept", token=kefu)
check("接入会话", status == 200 and data["conversation"]["status"] == "active", str(status))

status, data = call("POST", f"/api/conversations/{cid}/messages",
                    {"content": "您好，我是客服小唯，私有化部署 2 核 4G 起步", "client_msg_id": "a1"},
                    kefu)
check("客服回复", status == 200 and data["message"]["sender_type"] == "agent")

status, data = call("GET", f"/api/visitor/state?token={q(v_token)}")
check("访客看到回复", any(m["sender_type"] == "agent" for m in data["messages"]))
check("访客未读清零", data["conversation"]["unread_visitor"] == 0)

print("== 5. 备注 / 搜索 ==")
status, data = call("PATCH", f"/api/conversations/{cid}/note",
                    {"note": "高意向客户，周五回访"}, kefu)
check("写入会话备注", status == 200 and data["conversation"]["note"] == "高意向客户，周五回访")
status, data = call("GET", f"/api/search?q={q('私有化部署')}", token=kefu)
check("按消息内容搜索", status == 200 and any(r["conversation_id"] == cid for r in data["results"]))

print("== 6. 转接规则 ==")
stamp = str(int(time.time()))[-6:]
status, data = call("POST", "/api/agents",
                    {"username": "t" + stamp, "password": "kefu123", "display_name": "备用客服"},
                    admin)
check("新增备用坐席", status == 200)
backup_id = data["agent"]["id"]
status, data = call("PATCH", f"/api/agents/{backup_id}", {"status": "online"}, admin)
check("备用坐席置为在线", status == 200)

status, data = call("POST", f"/api/conversations/{cid}/transfer", {"agent_id": backup_id}, kefu)
check("转接给在线坐席", status == 200 and data["conversation"]["agent_id"] == backup_id)
call("PATCH", f"/api/agents/{backup_id}", {"status": "offline"}, admin)
# 另建一个从未上线的坐席，验证“不能转给离线坐席”
status, data = call("POST", "/api/agents",
                    {"username": "o" + stamp, "password": "kefu123", "display_name": "离线坐席"},
                    admin)
off_id = data["agent"]["id"]
status, data = call("POST", f"/api/conversations/{cid}/transfer", {"agent_id": off_id}, admin)
check("转接给离线坐席被拒 409", status == 409, str(status))
status, data = call("POST", f"/api/conversations/{cid}/transfer", {"agent_id": 0}, admin)
check("退回排队", status == 200 and data["conversation"]["status"] == "queued")

status, data = call("GET", f"/api/conversations/{cid}", token=kefu)
check("客服重新取回会话", status == 200)
call("POST", f"/api/conversations/{cid}/accept", token=kefu)

print("== 7. 权限隔离 ==")
status, data = call("POST", f"/api/conversations/{cid}/accept", token=admin)
check("管理员可介入", status in (200, 409))
call("POST", f"/api/conversations/{cid}/accept", token=kefu)
status, data = call("GET", "/api/conversations?limit=200", token=kefu)
alien = [c for c in data["conversations"]
         if c.get("agent_id") not in (None, ) and c["agent_name"] not in ("客服小唯",)]
check("客服列表不含他人会话", not alien, str([c["id"] for c in alien])[:80])
status, data = call("GET", "/api/auto-replies", token=kefu)
check("客服访问管理接口 403", status == 403)
status, data = call("GET", "/api/stats/agents", token=kefu)
check("客服访问绩效接口 403", status == 403)
status, data = call("GET", "/api/conversations/export.csv", token=kefu)
check("客服导出被拒 403", status == 403)

print("== 8. 结束与评价 ==")
status, data = call("POST", f"/api/conversations/{cid}/close", token=kefu)
check("结束会话", status == 200 and data["conversation"]["status"] == "closed")
status, data = call("POST", "/api/visitor/rating", {"token": v_token, "score": 5, "comment": "响应很快"})
check("提交评价", status == 200 and data["conversation"]["rating"] == 5)

print("== 9. 快捷话术归属 ==")
status, data = call("POST", "/api/quick-replies",
                    {"title": "个人话术", "content": "仅自己可用", "scope": "personal"}, kefu)
check("创建个人话术", status == 200 and data["quick_reply"]["agent_id"] is not None)
qr_id = data["quick_reply"]["id"]
status, data = call("POST", "/api/quick-replies",
                    {"title": "越权公共", "content": "x", "scope": "public"}, kefu)
check("客服不能建公共话术 403", status == 403)
status, data = call("DELETE", f"/api/quick-replies/{qr_id}", token=kefu)
check("客服可删自己的话术", status == 200)

print("== 10. 图片上传 ==")
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
req = urllib.request.Request(BASE + "/api/upload?token=" + q(v_token), data=png, method="POST")
req.add_header("Content-Type", "image/png")
with urllib.request.urlopen(req, timeout=20) as res:
    uploaded = json.loads(res.read().decode())
check("图片上传", str(uploaded.get("url", "")).startswith("/uploads/"))
with urllib.request.urlopen(BASE + uploaded["url"], timeout=20) as res:
    check("图片可访问", res.status == 200)

print("== 11. 统计 / 留言 / 审计 / 备份 ==")
status, data = call("GET", "/api/stats/overview", token=admin)
check("概览统计", status == 200 and data.get("today_conversations", 0) >= 1)

status, data = call("GET", "/api/stats/agents?days=7", token=admin)
check("坐席绩效", status == 200 and isinstance(data.get("agents"), list))
status, data = call("GET", "/api/stats/ratings?days=365", token=admin)
check("满意度分布", status == 200 and data.get("total", 0) >= 1)

status, lead = call("POST", "/api/visitor/lead",
                    {"token": v_token, "name": "王先生", "contact": "13800000000",
                     "content": "想了解报价"})
check("提交留言", status == 200 and lead.get("lead", {}).get("id"))
lead_id = lead["lead"]["id"]
status, data = call("GET", "/api/leads", token=admin)
check("留言列表", status == 200 and any(l["id"] == lead_id for l in data["leads"]))
status, data = call("PATCH", f"/api/leads/{lead_id}", {"status": "handled"}, admin)
check("标记留言已处理", status == 200)
status, body = call("GET", "/api/leads/export.csv", token=admin, raw=True)
check("留言导出含表头", body.decode("utf-8-sig").splitlines()[0].startswith("留言ID"))

status, data = call("GET", "/api/audit?limit=50", token=admin)
actions = [row["action"] for row in data.get("logs", [])]
check("审计记录登录", "login" in actions)
check("审计记录转接与结束", "transfer" in actions or "transfer_queue" in actions)
check("审计记录结束", "close" in actions)

status, body = call("GET", "/api/admin/backup", token=admin, raw=True)
check("数据库备份可下载", status == 200 and len(body) > 4096)

print("== 12. 自动回复与设置 ==")
status, data = call("POST", "/api/auto-replies",
                    {"keyword": "退款" + stamp, "reply": "退款请在订单页提交", "match_type": "contains"},
                    admin)
check("新增自动回复", status == 200)
rule_id = data["auto_reply"]["id"]
status, data = call("PATCH", f"/api/auto-replies/{rule_id}", {"enabled": False}, admin)
check("停用自动回复", status == 200 and data["auto_reply"]["enabled"] == 0)

status, data = call("PUT", "/api/settings", {"settings": {"site_name": "OpenKefu 演示站",
                                                          "work_hours": ""}}, admin)
check("更新设置", status == 200 and data["settings"]["site_name"] == "OpenKefu 演示站")
status, data = call("GET", f"/api/visitor/state?token={q(v_token)}")
check("访客读取到站点名", data["config"]["site_name"] == "OpenKefu 演示站")
check("空服务时间视为全天", data["config"]["in_work_hours"] is True)

print("== 13. 限流 ==")
status, data = call("POST", "/api/visitor/session", {"source": "ratelimit"})
spam_token = data["token"]
codes = []
for i in range(45):
    status, _ = call("POST", "/api/visitor/message", {"token": spam_token, "content": f"spam {i}"})
    codes.append(status)
check("触发 429 限流", 429 in codes, f"最后状态 {codes[-1]}")

print("== 14. 清理 ==")
status, data = call("DELETE", f"/api/agents/{backup_id}", token=admin)
check("删除备用坐席", status == 200)

print(f"\n结果：{ok} 通过 / {fail} 失败")
sys.exit(1 if fail else 0)
