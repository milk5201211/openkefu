# OpenKefu · 开源自托管在线客服系统

一套可私有化部署的在线客服系统：**访客聊天窗口 + 客服工作台 + 运营管理后台**，基于 WebSocket 的实时消息、SQLite 持久化，单进程即可运行。

不依赖 Redis、消息队列、前端构建链，也不把聊天记录交给任何第三方云服务。

[![License: MIT](https://img.shields.io/badge/license-MIT-2f6bff.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](https://www.python.org/)
[![Stack](https://img.shields.io/badge/stack-FastAPI%20%2B%20SQLite-0f9d58.svg)](#技术架构)
[![Tests](https://img.shields.io/badge/tests-28%20passed-brightgreen.svg)](tests)

![首页](docs/screenshots/home.png)

---

## 目录

- [功能](#功能)
- [界面](#界面)
- [快速开始](#快速开始)
- [嵌入到现有网站](#嵌入到现有网站)
- [配置项](#配置项)
- [技术架构](#技术架构)
- [数据模型](#数据模型)
- [API 一览](#api-一览)
- [测试](#测试)
- [部署与安全建议](#部署与安全建议)
- [已知限制与路线图](#已知限制与路线图)
- [关于命名与独立性声明](#关于命名与独立性声明)
- [License](#license)

---

## 功能

| 模块 | 能力 |
| --- | --- |
| 访客端 | 免登录匿名会话、文字与图片消息、历史消息、输入状态提示、断线自动重连、满意度评价、非工作时间/无人在线留言、图片预览、移动端适配 |
| 客服工作台 | 会话排队与自动分配、我的/全部视图、未读筛选、快捷回复（个人/公共）、转接（仅在线坐席，可退回队列）、结束会话、会话备注、在线/忙碌/离线状态、访客来源与设备信息 |
| 管理后台 | 坐席账号与角色、关键词自动回复增删改、公共/个人快捷话术增删改、会话与消息检索、会话备注编辑、CSV 导出、坐席绩效与满意度明细、留言跟进备注与重新打开、审计日志、数据库备份、站点配置、退出登录 |
| 实时链路 | WebSocket 双向推送、25s 心跳、指数退避重连、`client_msg_id` 幂等去重、新会话实时提醒 |
| 安全防护 | PBKDF2 密码哈希、HMAC 令牌、会话归属校验、上传类型校验、按访客令牌/IP 的滑动窗口限流、关键操作审计 |
| 接入方式 | 一行 `script` 悬浮组件、iframe 独立页、直接调用 REST API |
| 企业微信群聊 | 智能机器人 URL 回调、加密验签、消息去重、关键词自动回复、未命中转人工、客服回复同步群聊、发送失败重试 |

会话状态机：`queued（排队）→ active（进行中）→ closed（已结束）`。访客结束会话后可再次发起，系统自动开新会话。

## 界面

| 客服工作台 | 访客聊天窗口 |
| --- | --- |
| ![工作台](docs/screenshots/workbench.png) | ![访客端](docs/screenshots/visitor-chat.png) |

| 运营管理后台 | 悬浮组件嵌入效果 |
| --- | --- |
| ![管理后台](docs/screenshots/admin.png) | ![嵌入](docs/screenshots/widget-embed.png) |

## 快速开始

### 方式一：本地运行

```bash
git clone https://github.com/milk5201211/openkefu.git
cd openkefu

python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -r requirements.txt
python run.py
```

打开 <http://127.0.0.1:8000>：

- 访客端 <http://127.0.0.1:8000/visitor>
- 客服工作台 <http://127.0.0.1:8000/agent>
- 管理后台 <http://127.0.0.1:8000/admin>

**默认账号（首次启动自动创建，请立即修改）**

| 角色 | 账号 | 密码 |
| --- | --- | --- |
| 管理员 | `admin` | `admin123` |
| 客服 | `kefu01` | `kefu123` |

> 首次启动时可用环境变量 `KEFU_ADMIN_PASSWORD` / `KEFU_AGENT_PASSWORD` 覆盖初始密码，密码只在建库那一次写入。

### 方式二：Docker

```bash
docker compose up -d --build
# 访问 http://127.0.0.1:8000
```

数据持久化在 `./data`（SQLite 库 + 上传图片 + 签名密钥）。

## 嵌入到现有网站

在任意页面加入：

```html
<script>
  window.OpenKefuConfig = {
    siteName: "在线客服",
    subtitle: "有问题？点这里咨询",
    color: "#2563eb",
    position: "right"      // right | left
  };
</script>
<script src="https://你的域名/widget.js" async></script>
```

也可以直接 iframe 接入，样式随主题色变化：

```html
<iframe src="https://你的域名/visitor?embed=1" style="width:400px;height:640px;border:0"></iframe>
```

## 对接企业微信群聊

1. 将 OpenKefu 部署到公网 HTTPS 域名。
2. 登录管理后台，进入「企业微信群聊」，新增机器人并填写 **Token** 与 **Encoding-AESKey**。
3. 复制页面展示的回调地址，格式为 `https://你的域名/api/wecom/callback/{机器人ID}`。
4. 在企业微信管理后台创建智能机器人，选择 **API 模式 → 设置接收消息回调地址**，填入 Token、Encoding-AESKey 和回调地址。
5. 将机器人加入群聊。成员 `@机器人` 发送文本后，系统优先匹配「自动回复」规则；未命中时发送配置的兜底回复，并进入客服工作台等待人工接入。
6. 客服在工作台接入会话后，人工回复会通过企业微信 `response_url` 同步到群聊；发送失败可在消息下方重试。

> 普通群机器人 Webhook 只能主动往群里发消息，不能接收成员消息。本功能使用企业微信智能机器人的加密 URL 回调协议。群聊消息需要成员主动 `@机器人` 才会触发。

## 配置项

全部通过环境变量注入，无需改代码：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `KEFU_HOST` | `127.0.0.1` | 监听地址，容器内需设为 `0.0.0.0` |
| `KEFU_PORT` | `8000` | 监听端口 |
| `KEFU_DATA_DIR` | `./data` | 数据目录（库、上传文件、密钥） |
| `KEFU_DB_PATH` | `<data>/openkefu.db` | SQLite 路径 |
| `KEFU_UPLOAD_DIR` | `<data>/uploads` | 图片存储目录 |
| `KEFU_TOKEN_TTL` | `43200` | 登录令牌有效期（秒） |
| `KEFU_MAX_UPLOAD_MB` | `5` | 单张图片大小上限 |
| `KEFU_ADMIN_USER` / `KEFU_ADMIN_PASSWORD` | `admin` / `admin123` | 初始管理员，仅首次建库生效 |
| `KEFU_AGENT_USER` / `KEFU_AGENT_PASSWORD` | `kefu01` / `kefu123` | 初始客服，仅首次建库生效 |
| `KEFU_QUIET` | `0` | 设为 `1` 时启动不打印初始账号 |

站点名称、欢迎语、离线提示、服务时间、主题色、自动分配开关、机器人名称等，均在 **管理后台 → 系统设置** 中修改，落库生效。

## 技术架构

```
浏览器（访客 / 客服 / 管理员）
        │  HTTPS + WebSocket
        ▼
FastAPI 应用（单进程，uvicorn）
  ├─ REST 路由 /api/**        认证、会话、消息、坐席、规则、统计
  ├─ WebSocket /ws/visitor    访客实时收发
  ├─ WebSocket /ws/agent      工作台实时收发 + 在线状态
  └─ 静态资源 /assets /widget.js
        │
        ▼
SQLite（WAL）+ 本地 uploads 目录
```

**设计取舍**

- **不用 Redis**：单进程内用字典维护连接注册表（`app/hub.py`），水平扩展时替换成 Redis pub/sub 即可，其余代码不变。
- **不用 ORM**：`app/db.py` 是纯 SQL，schema 与查询一眼可读，方便二次开发。
- **不用前端框架**：原生 HTML/CSS/JS，无构建步骤，改完刷新即生效。
- **不用 JWT 库**：PBKDF2 密码哈希 + HMAC-SHA256 签名令牌，标准库实现，减少依赖面。

**目录结构**

```
openkefu/
├─ app/
│  ├─ main.py       # 路由、WebSocket、业务编排
│  ├─ db.py         # schema 与全部 SQL
│  ├─ auth.py       # 密码哈希、令牌签发与校验
│  ├─ hub.py        # 连接注册与消息扇出
│  ├─ wecom/        # 企业微信智能机器人渠道（加解密、回调、回复适配）
│  └─ config.py     # 环境变量配置
├─ web/
│  ├─ index.html    # 落地页
│  ├─ visitor.html  # 访客端
│  ├─ agent.html    # 客服工作台
│  ├─ admin.html    # 管理后台
│  ├─ widget.js     # 可嵌入悬浮组件
│  └─ assets/       # 样式与三端脚本
├─ tests/test_api.py
├─ scripts/smoke_test.py   # 对运行中实例做端到端冒烟
├─ run.py
├─ Dockerfile / docker-compose.yml
└─ requirements.txt
```

## 数据模型

| 表 | 作用 | 关键字段 |
| --- | --- | --- |
| `agents` | 坐席账号 | `username`、`password_hash`、`role`、`status` |
| `visitors` | 访客身份 | `token`、`name`、`ip`、`ua`、`referer` |
| `conversations` | 会话 | `status`、`agent_id`、`unread_agent/visitor`、`rating` |
| `messages` | 消息 | `sender_type`(visitor/agent/bot/system)、`kind`、`client_msg_id` |
| `settings` | 站点配置 | `key` / `value` |
| `quick_replies` | 快捷话术 | `title` / `content`、`agent_id`（NULL 为公共） |
| `auto_replies` | 关键词规则 | `keyword`、`match_type`、`enabled` |
| `leads` | 离线留言 | `name`、`contact`、`content`、`status` |
| `audit_logs` | 操作审计 | `agent_id`、`action`、`detail`、`ip` |
| `wecom_bots` | 企业微信机器人配置 | `token`、`aes_key`、`auto_reply_enabled`、`fallback_message` |
| `wecom_identities` | 企微用户与会话映射 | `bot_id`、`external_id`、`chat_id`、`visitor_id` |
| `wecom_messages` | 企微回调上下文与去重 | `msg_id`、`response_url`、`reply_json` |

## API 一览

认证：`Authorization: Bearer <token>`（登录接口返回）。访客接口使用访客 `token`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/login` | 坐席登录 |
| GET | `/api/auth/me` | 当前账号 |
| POST | `/api/visitor/session` | 创建/恢复访客会话 |
| GET | `/api/visitor/state` | 拉取会话与消息（轮询兜底） |
| POST | `/api/visitor/message` | 访客发消息 |
| POST | `/api/visitor/rating` | 提交满意度评价 |
| GET | `/api/conversations` | 会话列表（状态/关键词筛选） |
| GET | `/api/conversations/{id}` | 会话详情与消息 |
| POST | `/api/conversations/{id}/accept\|transfer\|close` | 接入 / 转接 / 结束 |
| POST | `/api/conversations/{id}/messages` | 客服发消息（企微会话自动同步） |
| POST | `/api/conversations/{id}/messages/{mid}/retry` | 重试发送失败的企业微信回复 |
| GET/POST | `/api/wecom/callback/{bot_id}` | 企业微信 URL 验证 / 消息回调 |
| GET/POST/PATCH/DELETE | `/api/admin/wecom/bots` | 企业微信机器人配置（管理员） |
| GET | `/api/conversations/export.csv` | 导出会话记录 |
| GET/POST/PATCH/DELETE | `/api/agents` `/api/agents/{id}` | 坐席管理（管理员） |
| GET/POST/PATCH/DELETE | `/api/auto-replies` | 自动回复规则（管理员） |
| GET/POST/PATCH/DELETE | `/api/quick-replies` | 快捷话术（含编辑） |
| GET | `/api/stats/overview?days=7` | 会话量、消息量、首响、满意度、趋势 |
| GET | `/api/stats/agents` / `/api/stats/ratings` | 坐席绩效 / 满意度明细（管理员） |
| GET | `/api/search?q=…` | 搜索当前角色可见的消息 |
| POST | `/api/visitor/lead` | 提交离线留言 |
| GET/PATCH | `/api/leads` `/api/leads/{id}` | 留言列表、跟进备注与处理状态（管理员） |
| GET | `/api/leads/export.csv` | 导出留言（管理员） |
| PATCH | `/api/conversations/{id}/note` | 保存会话备注 |
| GET | `/api/audit?limit=…` | 操作审计（管理员） |
| GET | `/api/admin/backup` | 下载 SQLite 一致性备份（管理员） |
| POST | `/api/upload?token=…` | 图片上传（≤5MB） |
| WS | `/ws/agent?token=…` | 工作台实时通道 |
| WS | `/ws/visitor?token=…&conversation_id=…` | 访客实时通道 |

## 测试

```bash
pip install -r requirements-dev.txt
pytest -q                    # 28 个接口与企微渠道用例
```

对已运行的实例做真实链路冒烟（含 WebSocket 之外的完整业务流程）：

```bash
python scripts/smoke_test.py http://127.0.0.1:8000
# 结果：53 通过 / 0 失败
```

## 部署与安全建议

### Docker Compose + Caddy 生产部署

将域名解析到云服务器，并开放 80/443 端口后执行：

```bash
cp .env.example .env
# 修改 .env 中的 DOMAIN、管理员密码、客服密码
docker compose -f deploy/compose.prod.yml up -d --build
docker compose -f deploy/compose.prod.yml ps
```

Caddy 会自动申请并续期 HTTPS 证书，同时代理 HTTP 与 WebSocket。应用数据和 Caddy 证书分别保存在命名卷中。查看日志：

```bash
docker compose -f deploy/compose.prod.yml logs -f openkefu
```

1. **反向代理 + HTTPS**：Nginx/Caddy 终止 TLS 并转发 WebSocket（`Upgrade`/`Connection` 头），`wss://` 才能正常握手。
2. **改掉初始密码**：登录后台后立即在「系统设置 → 修改我的密码」更新，并删除或改名默认 `kefu01`。
3. **数据备份**：备份 `data/` 目录即可（SQLite 已启用 WAL），也可在后台下载一致性备份。线上建议定时 `sqlite3 openkefu.db ".backup"`。
4. **限流与风控**：内置内存滑动窗口限流（访客消息按令牌 + IP、登录与上传按 IP）。多进程部署需改为 Redis 共享计数，并在网关层再做一层限制。
5. **多副本**：单进程模型下，多副本需要把 `hub.py` 的扇出改为 Redis pub/sub，并把 SQLite 换成 PostgreSQL。

Nginx 参考片段：

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
}
```

## 已知限制与路线图

- [x] 访客/客服/管理三端 + WebSocket 实时消息
- [x] 自动分配、转接、结束、评价、CSV 导出
- [x] 关键词自动回复、个人/公共快捷话术、站点配置
- [x] 离线留言、坐席绩效、满意度明细、审计与备份
- [x] 基础限流、会话权限隔离、桌面与移动端适配
- [x] 企业微信群聊 / 单聊智能机器人渠道、关键词回复与人工接管
- [ ] 访客黑名单
- [ ] 多渠道接入（微信公众号、邮件）
- [ ] 大模型接入（知识库问答、回复草稿）
- [ ] PostgreSQL / Redis 适配，支持多副本
- [ ] 消息已读回执与更细的质检报表

## 关于命名与独立性声明

本项目是一套**独立实现**的在线客服系统，用于学习、私有化部署与二次开发。

它与市面上名为「唯一客服」的商业产品（v1kf.com）及其开源版 `goflylivechat` **没有代码关系**：未复制、未改编、未打包其任何源码，技术栈（Python/FastAPI vs Go）、数据模型、前端实现均为重新设计，仅在产品能力范围上做对标。仓库名 `openkefu` 亦刻意避免与商业品牌混淆；如需改名，替换 `README`、`web/*.html` 中的名称即可。

如果你需要的是原项目，请直接访问其官方仓库。

## License

[MIT](LICENSE) © 2026 OpenKefu contributors

可自由商用、修改、分发，请保留版权声明。

---

### 附：启用 CI

`docs/ci.yml.example` 是 GitHub Actions 测试流水线模板。把它复制到 `.github/workflows/ci.yml` 并推送即可启用；注意推送 token 需要 `workflow` 权限（`gh auth refresh -s workflow`）。
