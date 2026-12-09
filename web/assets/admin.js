/* OpenKefu admin console */
(function () {
  const $ = (id) => document.getElementById(id);
  const root = () => $("viewRoot");

  const state = { me: null, view: "overview", settings: {}, agents: [] };

  /* ---------------- auth ---------------- */
  async function doLogin(event) {
    event.preventDefault();
    $("loginErr").textContent = "";
    try {
      const data = await App.api("/api/auth/login", {
        method: "POST", noAuth: true,
        body: { username: $("loginUser").value.trim(), password: $("loginPass").value },
      });
      if (data.agent.role !== "admin") {
        $("loginErr").textContent = "该账号不是管理员，请使用管理员账号登录";
        return;
      }
      App.setToken(data.token);
      state.me = data.agent;
      $("loginMask").style.display = "none";
      start();
    } catch (err) {
      $("loginErr").textContent = err.message;
    }
  }

  async function boot() {
    $("loginForm").addEventListener("submit", doLogin);
    if (!App.token) return;
    try {
      const data = await App.api("/api/auth/me");
      if (data.agent.role !== "admin") {
        $("loginErr").textContent = "当前账号不是管理员";
        return;
      }
      state.me = data.agent;
      $("loginMask").style.display = "none";
      start();
    } catch (err) {
      App.setToken("");
    }
  }

  function start() {
    $("footUser").textContent = state.me.display_name + "（" + state.me.username + "）";
    $("btnLogout").addEventListener("click", async () => {
      try { await App.api("/api/auth/logout", { method: "POST" }); } catch (e) { /* token may already be expired */ }
      App.setToken("");
      location.reload();
    });
    document.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-download]");
      if (!btn) return;
      btn.disabled = true;
      try {
        await App.download(btn.dataset.download, btn.dataset.filename || "");
        App.toast("下载已开始", "ok");
      } catch (err) { App.toast(err.message, "err"); }
      btn.disabled = false;
    });
    $("sideNav").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-view]");
      if (!btn) return;
      document.querySelectorAll("#sideNav button").forEach((b) => b.classList.toggle("active", b === btn));
      state.view = btn.dataset.view;
      render();
    });
    render();
    loadLeadBadge();
  }

  /* ---------------- router ---------------- */
  function render() {
    const views = {
      overview: renderOverview,
      conversations: renderConversations,
      leads: renderLeads,
      agents: renderAgents,
      performance: renderPerformance,
      ratings: renderRatings,
      wecom: renderWecom,
      auto: renderAutoReplies,
      quick: renderQuickReplies,
      audit: renderAudit,
      settings: renderSettings,
    };
    (views[state.view] || renderOverview)();
  }

  function head(title, desc, actions) {
    return '<div class="page-head"><div><h1>' + title + "</h1><p>" + desc + "</p></div>" +
      '<div class="acts">' + (actions || "") + "</div></div>";
  }

  /* ---------------- overview ---------------- */
  async function renderOverview() {
    root().innerHTML = head("运营概览", "实时掌握会话量、响应效率与满意度") +
      '<div class="stats-grid" id="statGrid"></div>' +
      '<div class="panel"><div class="panel-head"><h2>近 7 天趋势</h2>' +
      '<div class="legend"><span><i style="background:#bfd3fb"></i>会话数</span>' +
      '<span><i style="background:#99e2c8"></i>消息数（独立缩放）</span></div></div>' +
      '<div class="panel-body"><div class="chart" id="chart"></div></div></div>' +
      '<div class="panel"><div class="panel-head"><h2>最近会话</h2>' +
      '<button class="link-btn" data-download="/api/conversations/export.csv" data-filename="conversations.csv">导出 CSV</button></div>' +
      '<div id="recentWrap"></div></div>';

    try {
      const [stats, list] = await Promise.all([
        App.api("/api/stats/overview?days=7"),
        App.api("/api/conversations?limit=8"),
      ]);
      $("statGrid").innerHTML = [
        stat("今日会话", stats.today_conversations, "累计创建"),
        stat("今日消息", stats.today_messages, "收发总量"),
        stat("当前进行中", stats.open_now, "含排队 " + stats.queued_now + " 个"),
        stat("在线坐席", stats.online_agents, "可接待人数"),
        stat("平均首次响应", stats.avg_first_response, "秒", "从访客首条消息起算"),
        stat("满意度", stats.avg_rating || "—", "分", stats.rating_count + " 条评价"),
      ].join("");

      const maxConv = Math.max(1, ...stats.trend.map((d) => d.conversations));
      const maxMsg = Math.max(1, ...stats.trend.map((d) => d.messages));
      $("chart").innerHTML = stats.trend.map((d) =>
        '<div class="bar-wrap"><div class="bars">' +
        '<div class="bar" style="height:' + Math.max(4, (d.conversations / maxConv) * 100) +
        '%" data-tip="' + d.date + " 会话 " + d.conversations + '"></div>' +
        '<div class="bar msg" style="height:' + Math.max(4, (d.messages / maxMsg) * 100) +
        '%" data-tip="' + d.date + " 消息 " + d.messages + '"></div></div>' +
        '<div class="day">' + d.date + "</div></div>").join("");

      $("recentWrap").innerHTML = conversationTable(list.conversations || []);
    } catch (err) {
      showError(err);
    }
  }

  function stat(label, value, unit, hint) {
    return '<div class="stat"><div class="label">' + label + '</div><div class="value">' + value +
      (unit && unit !== "秒" && unit !== "分" ? "" : "") +
      '<small>' + (unit || "") + "</small></div>" +
      '<div class="hint">' + (hint || "") + "</div></div>";
  }

  function statusBadge(status) {
    const map = {
      active: '<span class="badge ok">进行中</span>',
      queued: '<span class="badge warn">排队中</span>',
      closed: '<span class="badge gray">已结束</span>',
    };
    return map[status] || status;
  }

  function conversationTable(rows) {
    if (!rows.length) return '<div class="empty">暂无会话数据</div>';
    return '<table class="grid"><thead><tr><th>会话</th><th>访客</th><th>客服</th><th>状态</th>' +
      "<th>最后消息</th><th>时间</th><th></th></tr></thead><tbody>" +
      rows.map((c) =>
        "<tr><td class=\"num\">#" + c.id + "</td><td>" + App.esc(c.visitor_name || "") +
        '</td><td>' + App.esc(c.agent_name || "—") + "</td><td>" + statusBadge(c.status) +
        '</td><td class="muted">' + App.esc(shorten(c.last_message || "—", 26)) +
        '</td><td class="num">' + App.fmtDateTime(c.last_message_at) +
        '</td><td class="table-actions"><button class="btn sm" data-transcript="' + c.id +
        '">查看</button></td></tr>').join("") +
      "</tbody></table>";
  }

  function shorten(text, max) {
    const s = String(text || "");
    return s.length > max ? s.slice(0, max) + "…" : s;
  }

  /* ---------------- conversations ---------------- */
  async function renderConversations(status, keyword) {
    status = status || "";
    keyword = keyword || "";
    root().innerHTML = head("会话记录", "检索全量会话，导出用于质检与复盘",
      '<button class="btn" data-download="/api/conversations/export.csv" data-filename="conversations.csv">导出 CSV</button>') +
      '<div class="panel"><div class="panel-head"><div class="filter-row">' +
      '<select id="fStatus"><option value="">全部状态</option>' +
      '<option value="active"' + (status === "active" ? " selected" : "") + ">进行中</option>" +
      '<option value="queued"' + (status === "queued" ? " selected" : "") + ">排队中</option>" +
      '<option value="closed"' + (status === "closed" ? " selected" : "") + ">已结束</option></select>" +
      '<input type="search" id="fKeyword" placeholder="搜索访客 / 会话 ID / 消息内容" value="' + App.esc(keyword) + '">' +
      '<button class="btn sm" id="btnFilter">筛选</button></div>' +
      '<span class="muted small" id="listCount"></span></div><div id="convTable"></div></div>';

    const load = async () => {
      try {
        const qs = "?limit=80&status=" + encodeURIComponent(status) +
          "&keyword=" + encodeURIComponent(keyword);
        const data = await App.api("/api/conversations" + qs);
        $("convTable").innerHTML = conversationTable(data.conversations || []);
        $("listCount").textContent = "共 " + (data.conversations || []).length + " 条（最多显示 80 条）";
      } catch (err) { showError(err); }
    };
    $("btnFilter").addEventListener("click", () =>
      renderConversations($("fStatus").value, $("fKeyword").value.trim()));
    $("fStatus").addEventListener("change", () =>
      renderConversations($("fStatus").value, $("fKeyword").value.trim()));
    await load();
  }

  /* ---------------- leads ---------------- */
  async function renderLeads(status) {
    status = status || "";
    root().innerHTML = head("访客留言", "客服离线或非工作时间收集的联系方式，及时跟进避免流失",
      '<button class="btn" data-download="/api/leads/export.csv" data-filename="leads.csv">导出 CSV</button>') +
      '<div class="panel"><div class="panel-head"><div class="filter-row">' +
      '<select id="lStatus"><option value="">全部状态</option>' +
      '<option value="new"' + (status === "new" ? " selected" : "") + ">待处理</option>" +
      '<option value="handled"' + (status === "handled" ? " selected" : "") + ">已处理</option></select>" +
      '<button class="btn sm" id="btnLeadFilter">筛选</button></div>' +
      '<span class="muted small" id="leadCount"></span></div><div id="leadTable"></div></div>';

    const load = async () => {
      try {
        const data = await App.api("/api/leads" + (status ? "?status=" + status : ""));
        const rows = data.leads || [];
        $("leadCount").textContent = "共 " + rows.length + " 条";
        $("leadTable").innerHTML = rows.length
          ? '<table class="grid"><thead><tr><th>ID</th><th>姓名</th><th>联系方式</th>' +
            "<th>留言内容</th><th>状态</th><th>时间</th><th></th></tr></thead><tbody>" +
            rows.map((l) =>
              '<tr><td class="num">' + l.id + "</td><td>" + App.esc(l.name) +
              '</td><td class="num">' + App.esc(l.contact) +
              '</td><td class="muted">' + App.esc(shorten(l.content, 40)) + "</td><td>" +
              (l.status === "handled" ? '<span class="badge ok">已处理</span>'
                : '<span class="badge warn">待处理</span>') +
              '</td><td class="num">' + App.fmtDateTime(l.created_at) +
              '</td><td class="table-actions">' +
              '<button class="btn sm" data-lead-detail="' + l.id + '">跟进</button>' +
              (l.status === "handled" ? '<button class="btn sm" data-lead-reopen="' + l.id + '">重新打开</button>'
                : '<button class="btn sm" data-lead="' + l.id + '">标记已处理</button>') +
              "</td></tr>").join("") + "</tbody></table>"
          : '<div class="empty">暂无留言</div>';

        $("leadTable").querySelectorAll("[data-lead]").forEach((btn) =>
          btn.addEventListener("click", async () => {
            try {
              await App.api("/api/leads/" + btn.dataset.lead, {
                method: "PATCH", body: { status: "handled" },
              });
              App.toast("已标记处理", "ok");
              load();
              loadLeadBadge();
            } catch (err) { App.toast(err.message, "err"); }
          }));
        $("leadTable").querySelectorAll("[data-lead-reopen]").forEach((btn) =>
          btn.addEventListener("click", async () => {
            try {
              await App.api("/api/leads/" + btn.dataset.leadReopen, {
                method: "PATCH", body: { status: "new" },
              });
              App.toast("已重新打开", "ok");
              load();
              loadLeadBadge();
            } catch (err) { App.toast(err.message, "err"); }
          }));
        $("leadTable").querySelectorAll("[data-lead-detail]").forEach((btn) =>
          btn.addEventListener("click", () => leadModal(rows.find((l) => l.id === Number(btn.dataset.leadDetail)))));
      } catch (err) { showError(err); }
    };
    $("btnLeadFilter").addEventListener("click", () => renderLeads($("lStatus").value));
    $("lStatus").addEventListener("change", () => renderLeads($("lStatus").value));
    await load();
  }

  function leadModal(lead) {
    if (!lead) return;
    const body =
      '<div class="filter-row"><span class="muted">' + App.esc(lead.name) + ' · ' +
      App.esc(lead.contact) + '</span>' + statusBadge(lead.status === "handled" ? "closed" : "queued") + "</div>" +
      '<p class="muted">' + App.esc(lead.content) + "</p>" +
      '<div class="field"><label>跟进备注</label><textarea id="leadNote" rows="4" maxlength="2000" placeholder="记录联系结果、下一步计划">' +
      App.esc(lead.followup_note || "") + "</textarea></div>" +
      (lead.handled_by_name ? '<p class="muted small">上次处理：' + App.esc(lead.handled_by_name) + " · " +
        App.fmtDateTime(lead.handled_at) + "</p>" : "");
    const modal = App.openModal("留言跟进 #" + lead.id, body,
      '<button class="btn" data-close>取消</button><button class="btn primary" id="saveLeadFollowup">保存跟进</button>');
    modal.querySelector("#saveLeadFollowup").addEventListener("click", async () => {
      const status = lead.status === "handled" ? "handled" : "new";
      try {
        await App.api("/api/leads/" + lead.id, {
          method: "PATCH", body: { status, note: modal.querySelector("#leadNote").value.trim() },
        });
        App.closeModal();
        App.toast("跟进记录已保存", "ok");
        renderLeads();
        loadLeadBadge();
      } catch (err) { App.toast(err.message, "err"); }
    });
  }

  async function loadLeadBadge() {
    try {
      const data = await App.api("/api/leads?status=new");
      const n = (data.leads || []).length;
      const badge = $("navLeadBadge");
      if (!badge) return;
      badge.hidden = !n;
      badge.textContent = n > 99 ? "99+" : String(n);
    } catch (e) { /* ignore */ }
  }

  /* ---------------- performance ---------------- */
  async function renderPerformance() {
    root().innerHTML = head("坐席绩效", "按接待量、响应速度与满意度对比团队表现") +
      '<div class="panel"><div class="panel-head"><h2>近 7 天</h2>' +
      '<div class="filter-row"><select id="pDays">' +
      '<option value="7">近 7 天</option><option value="30">近 30 天</option>' +
      '<option value="90">近 90 天</option></select></div></div><div id="perfTable"></div></div>';

    const load = async () => {
      try {
        const days = $("pDays").value;
        const data = await App.api("/api/stats/agents?days=" + days);
        const rows = data.agents || [];
        const maxMsg = Math.max(1, ...rows.map((r) => r.messages));
        $("perfTable").innerHTML =
          '<table class="grid"><thead><tr><th>坐席</th><th>状态</th><th>接待会话</th>' +
          "<th>已结束</th><th>发出消息</th><th>平均首次响应</th><th>满意度</th></tr></thead><tbody>" +
          rows.map((r) =>
            "<tr><td><span class=\"avatar\" style=\"width:26px;height:26px;font-size:11px;" +
            "display:inline-grid;vertical-align:middle;background:" + (r.color || "#2563eb") + '">' +
            App.esc(App.initials(r.display_name)) + "</span> " + App.esc(r.display_name) +
            '</td><td><span class="dot ' + (r.status === "online" ? "on" : r.status === "busy" ? "busy" : "off") +
            '"></span> ' + App.statusText(r.status) +
            '</td><td class="num">' + r.conversations + '</td><td class="num">' + r.closed +
            '</td><td class="num">' + r.messages +
            (r.messages ? '<div class="spark"><i style="width:' +
              Math.round((r.messages / maxMsg) * 100) + '%"></i></div>' : "") +
            "</td><td class=\"num\">" +
            (r.avg_first_response === null || r.avg_first_response === undefined
              ? '<span class="muted">暂无样本</span>'
              : (r.avg_first_response < 1 ? "&lt;1 秒" : r.avg_first_response + " 秒") +
                ' <span class="muted small">(' + r.response_samples + ")</span>") +
            '</td><td class="num">' + (r.avg_rating ? "★ " + r.avg_rating.toFixed(1) +
              ' <span class="muted small">(' + r.rating_count + ")</span>" : "—") +
            "</td></tr>").join("") + "</tbody></table>";
      } catch (err) { showError(err); }
    };
    $("pDays").addEventListener("change", load);
    await load();
  }

  /* ---------------- ratings ---------------- */
  async function renderRatings() {
    root().innerHTML = head("满意度", "评价分布与具体反馈，用于定位服务短板") +
      '<div class="panel"><div class="panel-head"><h2>评价分布</h2>' +
      '<div class="filter-row"><select id="rDays">' +
      '<option value="30">近 30 天</option><option value="90">近 90 天</option>' +
      '<option value="365">近一年</option></select></div></div>' +
      '<div class="panel-body" id="ratingBody"></div></div>' +
      '<div class="panel"><div class="panel-head"><h2>最新评价</h2></div><div id="ratingTable"></div></div>';

    const load = async () => {
      try {
        const data = await App.api("/api/stats/ratings?days=" + $("rDays").value);
        const dist = data.distribution || {};
        const max = Math.max(1, ...Object.values(dist));
        $("ratingBody").innerHTML =
          '<div class="rating-summary"><div class="score">' + (data.avg || "—") +
          '<small> / 5</small></div><div class="muted small">共 ' + data.total + " 条评价</div></div>" +
          [5, 4, 3, 2, 1].map((star) =>
            '<div class="dist-row"><span class="star-label">' + star + " 星</span>" +
            '<div class="dist-bar"><i style="width:' + Math.round(((dist[String(star)] || 0) / max) * 100) +
            '%"></i></div><span class="num">' + (dist[String(star)] || 0) + "</span></div>").join("");

        const rows = data.recent || [];
        $("ratingTable").innerHTML = rows.length
          ? '<table class="grid"><thead><tr><th>会话</th><th>访客</th><th>客服</th>' +
            "<th>评分</th><th>评价内容</th><th>时间</th></tr></thead><tbody>" +
            rows.map((r) =>
              '<tr><td class="num">#' + r.id + "</td><td>" + App.esc(r.visitor_name || "") +
              '</td><td>' + App.esc(r.agent_name || "—") +
              '</td><td><span class="rating-stars">' + "★".repeat(r.rating) + "</span> " + r.rating +
              '</td><td class="muted">' + App.esc(r.rating_comment || "—") +
              '</td><td class="num">' + App.fmtDateTime(r.closed_at || r.created_at) +
              "</td></tr>").join("") + "</tbody></table>"
          : '<div class="empty">暂无评价</div>';
      } catch (err) { showError(err); }
    };
    $("rDays").addEventListener("change", load);
    await load();
  }

  /* ---------------- audit ---------------- */
  async function renderAudit() {
    root().innerHTML = head("操作日志", "登录、转接、结束、账号与配置变更的审计轨迹") +
      '<div class="panel"><div class="panel-head"><h2>最近 200 条</h2></div><div id="auditTable"></div></div>';
    try {
      const data = await App.api("/api/audit?limit=200");
      const rows = data.logs || [];
      const LABEL = {
        login: "登录", login_failed: "登录失败", accept: "接入会话", close: "结束会话",
        transfer: "转接会话", transfer_queue: "退回排队", agent_create: "新增坐席",
        agent_update: "修改坐席", agent_delete: "删除坐席", settings_update: "修改设置",
        lead: "访客留言", lead_update: "留言跟进", backup: "数据备份", logout: "退出登录",
        quick_create: "新增话术", quick_update: "编辑话术", quick_delete: "删除话术",
        auto_create: "新增自动回复", auto_update: "编辑自动回复", auto_delete: "删除自动回复",
        note_update: "修改会话备注",
      };
      $("auditTable").innerHTML = rows.length
        ? '<table class="grid"><thead><tr><th>时间</th><th>操作人</th><th>动作</th>' +
          "<th>对象</th><th>详情</th><th>IP</th></tr></thead><tbody>" +
          rows.map((r) =>
            '<tr><td class="num">' + App.fmtDateTime(r.created_at) + "</td><td>" +
            App.esc(r.actor || "—") + "</td><td>" + App.esc(LABEL[r.action] || r.action) +
            '</td><td class="num">' + App.esc(r.target || "—") +
            '</td><td class="muted">' + App.esc(shorten(r.detail || "", 40)) +
            '</td><td class="num">' + App.esc(r.ip || "—") + "</td></tr>").join("") +
          "</tbody></table>"
        : '<div class="empty">暂无日志</div>';
    } catch (err) { showError(err); }
  }


  async function renderAgents() {
    root().innerHTML = head("坐席管理", "创建客服账号、调整角色与在线状态",
      '<button class="btn primary" id="btnAddAgent">新增坐席</button>') +
      '<div class="panel"><div id="agentTable"></div></div>';

    $("btnAddAgent").addEventListener("click", () => agentModal());
    await loadAgents();
  }

  async function loadAgents() {
    try {
      const data = await App.api("/api/agents");
      state.agents = data.agents || [];
      const rows = state.agents;
      $("agentTable").innerHTML = rows.length
        ? '<table class="grid"><thead><tr><th>名称</th><th>账号</th><th>角色</th><th>状态</th>' +
          "<th>进行中</th><th></th></tr></thead><tbody>" +
          rows.map((a) =>
            "<tr><td><span class=\"avatar\" style=\"width:26px;height:26px;font-size:11px;display:inline-grid;vertical-align:middle;background:" +
            (a.color || "#2563eb") + '">' + App.esc(App.initials(a.display_name)) + "</span> " +
            App.esc(a.display_name) + '</td><td class="num">' + App.esc(a.username) +
            "</td><td>" + (a.role === "admin" ? '<span class="badge blue">管理员</span>' : "客服") +
            "</td><td><span class=\"dot " + (a.status === "online" ? "on" : a.status === "busy" ? "busy" : "off") +
            '"></span> ' + App.statusText(a.status) + '</td><td class="num">' + (a.active_count || 0) +
            '</td><td class="table-actions">' +
            '<button class="btn sm" data-edit="' + a.id + '">编辑</button>' +
            (a.id === state.me.id ? "" : '<button class="btn danger sm" data-del="' + a.id + '">删除</button>') +
            "</td></tr>").join("") + "</tbody></table>"
        : '<div class="empty">暂无坐席</div>';

      $("agentTable").querySelectorAll("[data-edit]").forEach((btn) =>
        btn.addEventListener("click", () => agentModal(state.agents.find((a) => a.id === Number(btn.dataset.edit)))));
      $("agentTable").querySelectorAll("[data-del]").forEach((btn) =>
        btn.addEventListener("click", () => removeAgent(Number(btn.dataset.del))));
    } catch (err) { showError(err); }
  }

  function agentModal(agent) {
    const isNew = !agent;
    const body =
      '<div class="field"><label>账号</label><input type="text" id="mUser" value="' +
      (isNew ? "" : App.esc(agent.username)) + '"' + (isNew ? "" : " disabled") + "></div>" +
      '<div class="field" style="margin-top:12px"><label>显示名称</label><input type="text" id="mName" value="' +
      (isNew ? "" : App.esc(agent.display_name)) + '"></div>' +
      '<div class="field" style="margin-top:12px"><label>角色</label><select id="mRole">' +
      '<option value="agent"' + (!isNew && agent.role === "agent" ? " selected" : "") + ">客服</option>" +
      '<option value="admin"' + (!isNew && agent.role === "admin" ? " selected" : "") + ">管理员</option></select></div>" +
      (isNew ? "" : '<div class="field" style="margin-top:12px"><label>在线状态</label><select id="mStatus">' +
        '<option value="online"' + (agent.status === "online" ? " selected" : "") + '>在线</option>' +
        '<option value="busy"' + (agent.status === "busy" ? " selected" : "") + '>忙碌</option>' +
        '<option value="offline"' + (agent.status === "offline" ? " selected" : "") + '>离线</option></select></div>') +
      '<div class="field" style="margin-top:12px"><label>' + (isNew ? "登录密码" : "重置密码（留空则不修改）") +
      '</label><input type="password" id="mPass" placeholder="至少 6 位"></div>';

    const modal = App.openModal(isNew ? "新增坐席" : "编辑坐席", body,
      '<button class="btn" data-close>取消</button><button class="btn primary" id="mSave">保存</button>');

    modal.querySelector("#mSave").addEventListener("click", async () => {
      const username = modal.querySelector("#mUser").value.trim();
      const display_name = modal.querySelector("#mName").value.trim();
      const role = modal.querySelector("#mRole").value;
      const password = modal.querySelector("#mPass").value;
      try {
        if (isNew) {
          if (!username || !display_name || password.length < 6) throw new Error("请填写账号、名称与至少 6 位密码");
          await App.api("/api/agents", { method: "POST", body: { username, display_name, role, password } });
        } else {
          const patch = { display_name: display_name || agent.display_name, role };
          if (modal.querySelector("#mStatus")) patch.status = modal.querySelector("#mStatus").value;
          if (password) patch.password = password;
          await App.api("/api/agents/" + agent.id, { method: "PATCH", body: patch });
        }
        App.closeModal();
        App.toast("已保存", "ok");
        loadAgents();
      } catch (err) { App.toast(err.message, "err"); }
    });
  }

  async function removeAgent(id) {
    if (!confirm("确认删除该坐席？其进行中的会话将回到排队状态。")) return;
    try {
      await App.api("/api/agents/" + id, { method: "DELETE" });
      App.toast("已删除", "ok");
      loadAgents();
    } catch (err) { App.toast(err.message, "err"); }
  }

  /* ---------------- WeCom group channel ---------------- */
  async function renderWecom() {
    state.wecomEditing = null;
    root().innerHTML = head("企业微信群聊", "配置智能机器人回调，群内 @机器人即可自动回复，未命中时可转人工") +
      '<div class="panel"><div class="panel-head"><h2 id="wecomFormTitle">新增机器人</h2>' +
      '<span class="badge blue">API 回调模式</span></div><div class="panel-body">' +
      '<div class="form-grid">' +
      '<div class="field"><label for="wecomName">机器人名称</label><input id="wecomName" maxlength="64" placeholder="例如：售后支持机器人"></div>' +
      '<div class="field"><label for="wecomToken">Token</label><input id="wecomToken" type="password" maxlength="64" autocomplete="new-password" placeholder="企业微信后台配置的 Token"></div>' +
      '<div class="field"><label for="wecomAes">Encoding-AESKey</label><input id="wecomAes" type="password" maxlength="43" autocomplete="new-password" placeholder="43 位 Base64 密钥"></div>' +
      '<div class="field"><label for="wecomFallback">未命中回复</label><input id="wecomFallback" maxlength="2000" value="已收到您的问题，客服将尽快接入。"></div>' +
      '<div class="field full"><label for="wecomWelcome">单聊欢迎语</label><textarea id="wecomWelcome" rows="2" maxlength="2000" placeholder="用户当天首次进入机器人单聊时发送，可留空"></textarea></div>' +
      '<label class="switch-row"><input id="wecomEnabled" type="checkbox" checked> 启用渠道</label>' +
      '<label class="switch-row"><input id="wecomAuto" type="checkbox" checked> 启用关键词自动回复</label>' +
      '</div><div class="acts" style="margin-top:14px"><button class="btn primary" id="btnSaveWecom">保存机器人</button>' +
      '<button class="btn" id="btnCancelWecom" hidden>取消编辑</button></div>' +
      '<p class="muted small" style="margin-top:12px">Token 与 Encoding-AESKey 保存后不会回显。回调地址必须使用公网 HTTPS 域名，并在企业微信智能机器人后台选择「设置接收消息回调地址」。</p>' +
      '</div></div><div class="panel"><div class="panel-head"><h2>已配置机器人</h2>' +
      '<span class="muted small" id="wecomCount"></span></div><div id="wecomList"></div></div>';

    $("wecomToken").placeholder = "企业微信后台配置的 Token";
    $("wecomAes").placeholder = "43 位 Base64 密钥";
    $("btnSaveWecom").textContent = "保存机器人";
    $("btnSaveWecom").addEventListener("click", saveWecomBot);
    $("btnCancelWecom").addEventListener("click", () => renderWecom());
    await loadWecomBots();
  }

  async function loadWecomBots() {
    try {
      const data = await App.api("/api/admin/wecom/bots");
      const bots = data.bots || [];
      $("wecomCount").textContent = "共 " + bots.length + " 个";
      $("wecomList").innerHTML = bots.length ? bots.map((bot) => {
        const callback = location.origin + bot.callback_path;
        return '<div class="panel-body" style="border-bottom:1px solid var(--line)">' +
          '<div class="filter-row" style="justify-content:space-between;align-items:flex-start">' +
          '<div><b>' + App.esc(bot.name) + '</b> ' +
          (bot.enabled ? '<span class="badge ok">已启用</span>' : '<span class="badge gray">已停用</span>') +
          ' <span class="badge ' + (bot.auto_reply_enabled ? 'blue' : 'gray') + '">' +
          (bot.auto_reply_enabled ? '自动回复' : '仅人工') + '</span>' +
          '<div class="muted small" style="margin-top:6px">关联会话 ' + bot.conversation_count +
          ' · 更新于 ' + App.fmtDateTime(bot.updated_at) + '</div></div>' +
          '<div class="table-actions"><button class="btn sm" data-wecom-edit="' + bot.id + '">编辑</button>' +
          '<button class="btn sm" data-wecom-copy="' + App.esc(callback) + '">复制回调地址</button>' +
          '<button class="btn sm danger" data-wecom-delete="' + bot.id + '">删除</button></div></div>' +
          '<div class="muted small" style="margin-top:10px;word-break:break-all">' + App.esc(callback) + '</div>' +
          '<div class="muted small" style="margin-top:4px">未命中回复：' + App.esc(bot.fallback_message || '—') + '</div>' +
          '</div>';
      }).join("") : '<div class="empty">尚未配置企业微信机器人</div>';

      $("wecomList").querySelectorAll("[data-wecom-edit]").forEach((btn) =>
        btn.addEventListener("click", () => editWecomBot(bots.find((b) => b.id === Number(btn.dataset.wecomEdit)))));
      $("wecomList").querySelectorAll("[data-wecom-copy]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          try { await navigator.clipboard.writeText(btn.dataset.wecomCopy); App.toast("回调地址已复制", "ok"); }
          catch (err) { App.toast("复制失败，请手动选择地址", "err"); }
        }));
      $("wecomList").querySelectorAll("[data-wecom-delete]").forEach((btn) =>
        btn.addEventListener("click", () => deleteWecomBot(Number(btn.dataset.wecomDelete))));
    } catch (err) { showError(err); }
  }

  function editWecomBot(bot) {
    if (!bot) return;
    state.wecomEditing = bot.id;
    $("wecomFormTitle").textContent = "编辑机器人 · " + bot.name;
    $("wecomName").value = bot.name;
    $("wecomToken").value = "";
    $("wecomAes").value = "";
    $("wecomToken").placeholder = "已保存，留空表示不修改";
    $("wecomAes").placeholder = "已保存，留空表示不修改";
    $("wecomFallback").value = bot.fallback_message || "";
    $("wecomWelcome").value = bot.welcome_message || "";
    $("wecomEnabled").checked = bot.enabled;
    $("wecomAuto").checked = bot.auto_reply_enabled;
    $("btnSaveWecom").textContent = "保存修改";
    $("btnCancelWecom").hidden = false;
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function saveWecomBot() {
    const name = $("wecomName").value.trim();
    if (!name) return App.toast("请填写机器人名称", "err");
    const body = {
      name,
      enabled: $("wecomEnabled").checked,
      auto_reply_enabled: $("wecomAuto").checked,
      fallback_message: $("wecomFallback").value.trim(),
      welcome_message: $("wecomWelcome").value.trim(),
    };
    const token = $("wecomToken").value.trim();
    const aesKey = $("wecomAes").value.trim();
    if (!state.wecomEditing || token) body.token = token;
    if (!state.wecomEditing || aesKey) body.aes_key = aesKey;
    if (!state.wecomEditing && (!token || !aesKey)) return App.toast("请填写 Token 和 Encoding-AESKey", "err");
    try {
      await App.api(state.wecomEditing ? "/api/admin/wecom/bots/" + state.wecomEditing : "/api/admin/wecom/bots", {
        method: state.wecomEditing ? "PATCH" : "POST", body,
      });
      App.toast("机器人配置已保存", "ok");
      renderWecom();
    } catch (err) { App.toast(err.message, "err"); }
  }

  async function deleteWecomBot(id) {
    if (!window.confirm("确认删除该机器人配置？历史会话会保留，但进行中的会话需先结束。")) return;
    try {
      await App.api("/api/admin/wecom/bots/" + id, { method: "DELETE" });
      App.toast("机器人已删除", "ok");
      renderWecom();
    } catch (err) { App.toast(err.message, "err"); }
  }

  /* ---------------- auto replies ---------------- */
  async function renderAutoReplies() {
    root().innerHTML = head("自动回复", "访客消息命中关键词时，机器人先行应答，减少等待") +
      '<div class="panel"><div class="panel-head"><h2>新增规则</h2></div><div class="panel-body">' +
      '<div class="filter-row">' +
      '<input type="text" id="aKeyword" placeholder="关键词，如：价格" style="min-width:150px">' +
      '<select id="aType"><option value="contains">包含关键词</option><option value="exact">完全匹配</option></select>' +
      '<input type="text" id="aReply" placeholder="自动回复内容" style="flex:1;min-width:240px">' +
      '<button class="btn primary sm" id="btnAddAuto">添加规则</button></div></div></div>' +
      '<div class="panel"><div class="panel-head"><h2>规则列表</h2><span class="muted small">' +
      "仅在会话尚未分配给客服时生效</span></div><div id=\"autoTable\"></div></div>";

    $("btnAddAuto").addEventListener("click", async () => {
      const keyword = $("aKeyword").value.trim();
      const reply = $("aReply").value.trim();
      if (!keyword || !reply) return App.toast("请填写关键词与回复内容", "err");
      try {
        await App.api("/api/auto-replies", {
          method: "POST",
          body: { keyword, reply, match_type: $("aType").value, enabled: true },
        });
        $("aKeyword").value = ""; $("aReply").value = "";
        App.toast("已添加", "ok");
        loadAuto();
      } catch (err) { App.toast(err.message, "err"); }
    });

    await loadAuto();
  }

  async function loadAuto() {
    try {
      const data = await App.api("/api/auto-replies");
      const rows = data.auto_replies || [];
      $("autoTable").innerHTML = rows.length
        ? '<table class="grid"><thead><tr><th>关键词</th><th>匹配方式</th><th>回复内容</th><th>启用</th><th></th></tr></thead><tbody>' +
          rows.map((r) =>
            "<tr><td>" + App.esc(r.keyword) + '</td><td class="muted">' +
            (r.match_type === "exact" ? "完全匹配" : "包含") + "</td><td>" +
            App.esc(shorten(r.reply, 40)) + '</td><td><button class="switch ' +
            (r.enabled ? "on" : "") + '" data-toggle="' + r.id + '"></button></td>' +
            '<td class="table-actions"><button class="btn sm" data-edit-auto="' + r.id + '">编辑</button>' +
            '<button class="btn danger sm" data-remove="' + r.id + '">删除</button></td></tr>'
          ).join("") + "</tbody></table>"
        : '<div class="empty">暂无规则</div>';

      $("autoTable").querySelectorAll("[data-toggle]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const on = btn.classList.contains("on");
          try {
            await App.api("/api/auto-replies/" + btn.dataset.toggle, {
              method: "PATCH", body: { enabled: !on },
            });
            btn.classList.toggle("on");
          } catch (err) { App.toast(err.message, "err"); }
        });
      });
      $("autoTable").querySelectorAll("[data-edit-auto]").forEach((btn) => {
        btn.addEventListener("click", () => autoModal(rows.find((r) => r.id === Number(btn.dataset.editAuto))));
      });
      $("autoTable").querySelectorAll("[data-remove]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm("删除该规则？")) return;
          try {
            await App.api("/api/auto-replies/" + btn.dataset.remove, { method: "DELETE" });
            loadAuto();
          } catch (err) { App.toast(err.message, "err"); }
        });
      });
    } catch (err) { showError(err); }
  }

  function autoModal(rule) {
    if (!rule) return;
    const body =
      '<div class="field"><label>关键词</label><input id="editAutoKeyword" maxlength="64" value="' + App.esc(rule.keyword) + '"></div>' +
      '<div class="field" style="margin-top:12px"><label>匹配方式</label><select id="editAutoType">' +
      '<option value="contains"' + (rule.match_type === "contains" ? " selected" : "") + '>包含关键词</option>' +
      '<option value="exact"' + (rule.match_type === "exact" ? " selected" : "") + '>完全匹配</option></select></div>' +
      '<div class="field" style="margin-top:12px"><label>回复内容</label><textarea id="editAutoReply" rows="3" maxlength="2000">' +
      App.esc(rule.reply) + "</textarea></div>";
    const modal = App.openModal("编辑自动回复", body,
      '<button class="btn" data-close>取消</button><button class="btn primary" id="saveAutoEdit">保存</button>');
    modal.querySelector("#saveAutoEdit").addEventListener("click", async () => {
      const keyword = modal.querySelector("#editAutoKeyword").value.trim();
      const reply = modal.querySelector("#editAutoReply").value.trim();
      if (!keyword || !reply) return App.toast("关键词与回复内容不能为空", "err");
      try {
        await App.api("/api/auto-replies/" + rule.id, {
          method: "PATCH", body: { keyword, reply, match_type: modal.querySelector("#editAutoType").value },
        });
        App.closeModal(); App.toast("规则已更新", "ok"); loadAuto();
      } catch (err) { App.toast(err.message, "err"); }
    });
  }

  /* ---------------- quick replies ---------------- */
  async function renderQuickReplies() {
    root().innerHTML = head("快捷回复", "客服工作台可一键插入的高频话术，可设为公共或指定坐席个人使用") +
      '<div class="panel"><div class="panel-head"><h2>新增话术</h2></div><div class="panel-body">' +
      '<div class="filter-row"><input type="text" id="qTitle" placeholder="标题，如：问候语" style="min-width:150px">' +
      '<input type="text" id="qContent" placeholder="话术内容" style="flex:1;min-width:240px">' +
      '<select id="qScope"><option value="public">公共话术</option>' +
      '<option value="personal">我的个人话术</option></select>' +
      '<button class="btn primary sm" id="btnAddQuick">添加</button></div></div></div>' +
      '<div class="panel"><div class="panel-head"><h2>话术列表</h2></div><div id="quickTable"></div></div>';

    $("btnAddQuick").addEventListener("click", async () => {
      const title = $("qTitle").value.trim();
      const content = $("qContent").value.trim();
      if (!title || !content) return App.toast("请填写标题与内容", "err");
      try {
        await App.api("/api/quick-replies", {
          method: "POST",
          body: { title, content, scope: $("qScope").value },
        });
        $("qTitle").value = ""; $("qContent").value = "";
        App.toast("已添加", "ok");
        loadQuick();
      } catch (err) { App.toast(err.message, "err"); }
    });

    await loadQuick();
  }

  async function loadQuick() {
    try {
      const data = await App.api("/api/quick-replies");
      const rows = data.quick_replies || [];
      $("quickTable").innerHTML = rows.length
        ? '<table class="grid"><thead><tr><th>标题</th><th>内容</th><th>归属</th><th></th></tr></thead><tbody>' +
          rows.map((r) =>
            "<tr><td>" + App.esc(r.title) + '</td><td class="muted">' + App.esc(r.content) +
            '</td><td><span class="badge ' + (r.agent_id ? "blue" : "gray") + '">' +
            (r.agent_id ? "个人" : "公共") + "</span>" +
            (r.owner_name ? ' <span class="muted small">' + App.esc(r.owner_name) + "</span>" : "") +
            '</td><td class="table-actions"><button class="btn sm" data-edit-quick="' + r.id + '">编辑</button>' +
            '<button class="btn danger sm" data-remove="' + r.id +
            '">删除</button></td></tr>').join("") + "</tbody></table>"
        : '<div class="empty">暂无话术</div>';

      $("quickTable").querySelectorAll("[data-edit-quick]").forEach((btn) => {
        btn.addEventListener("click", () => quickModal(rows.find((r) => r.id === Number(btn.dataset.editQuick))));
      });
      $("quickTable").querySelectorAll("[data-remove]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm("删除该话术？")) return;
          try {
            await App.api("/api/quick-replies/" + btn.dataset.remove, { method: "DELETE" });
            loadQuick();
          } catch (err) { App.toast(err.message, "err"); }
        });
      });
    } catch (err) { showError(err); }
  }

  function quickModal(item) {
    if (!item) return;
    const body =
      '<div class="field"><label>标题</label><input id="editQuickTitle" maxlength="64" value="' + App.esc(item.title) + '"></div>' +
      '<div class="field" style="margin-top:12px"><label>内容</label><textarea id="editQuickContent" rows="3" maxlength="2000">' +
      App.esc(item.content) + "</textarea></div>" +
      '<div class="field" style="margin-top:12px"><label>归属</label><select id="editQuickScope">' +
      '<option value="public"' + (!item.agent_id ? " selected" : "") + '>公共话术</option>' +
      '<option value="personal"' + (item.agent_id ? " selected" : "") + '>我的个人话术</option></select></div>';
    const modal = App.openModal("编辑快捷话术", body,
      '<button class="btn" data-close>取消</button><button class="btn primary" id="saveQuickEdit">保存</button>');
    modal.querySelector("#saveQuickEdit").addEventListener("click", async () => {
      const title = modal.querySelector("#editQuickTitle").value.trim();
      const content = modal.querySelector("#editQuickContent").value.trim();
      if (!title || !content) return App.toast("标题与内容不能为空", "err");
      try {
        await App.api("/api/quick-replies/" + item.id, {
          method: "PATCH", body: { title, content, scope: modal.querySelector("#editQuickScope").value },
        });
        App.closeModal(); App.toast("话术已更新", "ok"); loadQuick();
      } catch (err) { App.toast(err.message, "err"); }
    });
  }

  /* ---------------- settings ---------------- */
  async function renderSettings() {
    root().innerHTML = head("系统设置", "站点信息、接待规则与账号安全") + '<div id="settingsForm"></div>';
    try {
      const data = await App.api("/api/settings");
      state.settings = data.settings || {};
      const s = state.settings;
      $("settingsForm").innerHTML =
        '<div class="panel"><div class="panel-head"><h2>站点信息</h2></div><div class="panel-body">' +
        '<div class="form-grid">' +
        field("site_name", "站点名称", s.site_name) +
        field("work_hours", "服务时间", s.work_hours, "如 09:00-18:00，留空表示 7×24 小时") +
        field("bot_name", "机器人名称", s.bot_name) +
        field("accent_color", "主题色", s.accent_color, "#2563eb") +
        '<div class="full">' + area("welcome_message", "欢迎语", s.welcome_message) + "</div>" +
        '<div class="full">' + area("offline_message", "离线留言提示", s.offline_message) + "</div>" +
        "</div></div></div>" +
        '<div class="panel"><div class="panel-head"><h2>接待规则</h2></div><div class="panel-body">' +
        '<div class="switch-row"><button class="switch ' + (s.auto_assign === "1" ? "on" : "") +
        '" id="swAssign"></button><div><div class="switch-label">自动分配坐席</div>' +
        '<div class="switch-hint">访客发起会话时，自动分配给当前在线且负载最低的客服</div></div></div>' +
        '<div class="switch-row"><button class="switch ' + (s.auto_reply_enabled === "1" ? "on" : "") +
        '" id="swAuto"></button><div><div class="switch-label">启用关键词自动回复</div>' +
        '<div class="switch-hint">会话未分配客服时，命中关键词先由机器人应答</div></div></div>' +
        "</div></div>" +
        '<div class="panel"><div class="panel-head"><h2>修改我的密码</h2></div><div class="panel-body">' +
        '<div class="filter-row"><input type="password" id="newPass" placeholder="新密码，至少 6 位" style="min-width:220px">' +
        '<input type="password" id="newPass2" placeholder="再次输入" style="min-width:220px">' +
        '<button class="btn" id="btnChangePass">更新密码</button></div></div></div>' +
        '<div class="panel"><div class="panel-head"><h2>数据维护</h2></div><div class="panel-body">' +
        '<p class="muted small" style="margin:0 0 12px">备份文件为 SQLite 一致快照，可直接用于迁移或恢复。' +
        '恢复方式：停止服务后用备份覆盖 <code>data/openkefu.db</code> 再启动。</p>' +
        '<button class="btn" data-download="/api/admin/backup">下载数据库备份</button>' +
        "</div></div>" +
        '<div class="filter-row"><button class="btn primary" id="btnSaveSettings">保存设置</button>' +
        '<button class="btn ghost" id="btnReload">还原</button></div>';

      $("swAssign").addEventListener("click", () => $("swAssign").classList.toggle("on"));
      $("swAuto").addEventListener("click", () => $("swAuto").classList.toggle("on"));
      $("btnReload").addEventListener("click", renderSettings);
      $("btnSaveSettings").addEventListener("click", saveSettings);
      $("btnChangePass").addEventListener("click", changePassword);
    } catch (err) { showError(err); }
  }

  function field(key, label, value, placeholder) {
    return '<div class="field"><label>' + label + '</label><input type="text" data-setting="' + key +
      '" value="' + App.esc(value || "") + '" placeholder="' + App.esc(placeholder || "") + '"></div>';
  }

  function area(key, label, value) {
    return '<div class="field"><label>' + label + '</label><textarea rows="2" data-setting="' + key + '">' +
      App.esc(value || "") + "</textarea></div>";
  }

  async function saveSettings() {
    const payload = {};
    document.querySelectorAll("[data-setting]").forEach((el) => {
      payload[el.dataset.setting] = el.value;
    });
    payload.auto_assign = $("swAssign").classList.contains("on") ? "1" : "0";
    payload.auto_reply_enabled = $("swAuto").classList.contains("on") ? "1" : "0";
    try {
      await App.api("/api/settings", { method: "PUT", body: { settings: payload } });
      App.toast("设置已保存", "ok");
      state.settings = (await App.api("/api/settings")).settings;
    } catch (err) { App.toast(err.message, "err"); }
  }

  async function changePassword() {
    const p1 = $("newPass").value;
    const p2 = $("newPass2").value;
    if (p1.length < 6) return App.toast("密码至少 6 位", "err");
    if (p1 !== p2) return App.toast("两次输入不一致", "err");
    try {
      await App.api("/api/agents/" + state.me.id, { method: "PATCH", body: { password: p1 } });
      $("newPass").value = ""; $("newPass2").value = "";
      App.toast("密码已更新", "ok");
    } catch (err) { App.toast(err.message, "err"); }
  }

  /* ---------------- transcript modal ---------------- */
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-transcript]");
    if (!btn) return;
    try {
      const data = await App.api("/api/conversations/" + btn.dataset.transcript);
      const c = data.conversation;
      const body =
        '<div class="filter-row" style="margin-bottom:12px">' + statusBadge(c.status) +
        '<span class="muted small">访客 ' + App.esc(c.visitor_name) + " · 客服 " +
        App.esc(c.agent_name || "未分配") + " · " + App.fmtDateTime(c.created_at) + "</span></div>" +
        '<div class="field" style="margin-bottom:12px"><label>会话备注（仅客服与管理员可见）</label>' +
        '<textarea id="transcriptNote" rows="2" maxlength="1000">' + App.esc(c.note || "") + "</textarea></div>" +
        '<div class="transcript"><div class="msg-list">' +
        (data.messages || []).map((m) => {
          if (m.sender_type === "system" || m.kind === "system") {
            return '<div class="msg system"><div class="bubble">' + App.esc(m.content) + "</div></div>";
          }
          const mine = m.sender_type !== "visitor";
          const name = m.sender_name || (m.sender_type === "visitor" ? "访客" : "客服");
          return '<div class="msg ' + (mine ? "mine" : "theirs") + '"><div><div class="bubble">' +
            (m.kind === "image" ? '<img src="' + App.esc(m.content) + '" alt="图片">' : App.esc(m.content)) +
            '</div><div class="meta">' + App.esc(name) + " · " + App.fmtDateTime(m.created_at) +
            "</div></div></div>";
        }).join("") + "</div></div>";
      const modal = App.openModal("会话 #" + c.id + " 对话记录", body,
        '<button class="btn" data-close>关闭</button><button class="btn primary" id="saveTranscriptNote">保存备注</button>');
      modal.querySelector("#saveTranscriptNote").addEventListener("click", async () => {
        try {
          await App.api("/api/conversations/" + c.id + "/note", {
            method: "PATCH", body: { note: modal.querySelector("#transcriptNote").value.trim() },
          });
          App.toast("会话备注已保存", "ok");
          App.closeModal();
          if (state.view === "conversations") renderConversations();
        } catch (err) { App.toast(err.message, "err"); }
      });
    } catch (err) { App.toast(err.message, "err"); }
  });

  function showError(err) {
    if (err.status === 401) {
      App.setToken("");
      $("loginMask").style.display = "grid";
      $("loginErr").textContent = "登录已失效，请重新登录";
      return;
    }
    if (err.status === 403) {
      root().innerHTML = '<div class="admin-login-note"><h3>需要管理员权限</h3>' +
        '<p class="muted">当前账号没有访问该模块的权限，请使用管理员账号登录。</p></div>';
      return;
    }
    root().innerHTML = '<div class="admin-login-note"><h3>加载失败</h3><p class="muted">' +
      App.esc(err.message) + "</p></div>";
  }

  boot();
})();
