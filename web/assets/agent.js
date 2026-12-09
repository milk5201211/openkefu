/* OpenKefu agent workbench */
(function () {
  const $ = (id) => document.getElementById(id);

  const state = {
    me: null,
    tab: "active",
    lists: { active: [], queued: [], closed: [] },
    current: null,
    messages: [],
    agents: [],
    quickReplies: [],
    socket: null,
    search: "",
    unreadOnly: false,
    typingTimer: null,
    lastTypingAt: 0,
    refreshTimer: null,
  };

  /* ------------------------------------------------------------------ */
  /* auth                                                                */
  /* ------------------------------------------------------------------ */
  function showLogin(message) {
    $("loginMask").style.display = "grid";
    $("loginErr").textContent = message || "";
  }

  function hideLogin() {
    $("loginMask").style.display = "none";
  }

  async function doLogin(event) {
    event.preventDefault();
    $("loginErr").textContent = "";
    const btn = $("btnLogin");
    btn.disabled = true;
    try {
      const data = await App.api("/api/auth/login", {
        method: "POST",
        noAuth: true,
        body: { username: $("loginUser").value.trim(), password: $("loginPass").value },
      });
      App.setToken(data.token);
      state.me = data.agent;
      hideLogin();
      await start();
    } catch (err) {
      $("loginErr").textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  }

  async function boot() {
    $("loginForm").addEventListener("submit", doLogin);
    $("btnLogout").addEventListener("click", async () => {
      try { await App.api("/api/auth/logout", { method: "POST" }); } catch (e) {}
      App.setToken("");
      location.reload();
    });

    if (!App.token) return showLogin("");
    try {
      const data = await App.api("/api/auth/me");
      state.me = data.agent;
      hideLogin();
      await start();
    } catch (err) {
      App.setToken("");
      showLogin("登录状态已失效，请重新登录");
    }
  }

  /* ------------------------------------------------------------------ */
  /* shell                                                               */
  /* ------------------------------------------------------------------ */
  async function start() {
    renderMe();
    bindUi();
    await Promise.all([refresh(), loadAgents(), loadQuickReplies()]);
    bindSocket();
  }

  function renderMe() {
    if (!state.me) return;
    $("myName").textContent = state.me.display_name;
    $("myAvatar").textContent = App.initials(state.me.display_name);
    $("myAvatar").style.background = state.me.color || "#2563eb";
    $("myStatus").value = state.me.status === "offline" ? "offline" : state.me.status;
    paintDot();
  }

  function paintDot() {
    const status = $("myStatus").value;
    $("myDot").className = "dot " + (status === "online" ? "on" : status === "busy" ? "busy" : "off");
  }

  function bindUi() {
    if (window.matchMedia("(max-width: 860px)").matches) {
      $("agentInput").placeholder = "输入回复内容…";
      $("search").placeholder = "搜索会话或消息";
    }
    $("myStatus").addEventListener("change", async () => {
      paintDot();
      const status = $("myStatus").value;
      try {
        const res = await App.api("/api/agents/me", { method: "PATCH", body: { status } });
        state.me = res.agent;
        if (state.socket) state.socket.send({ type: "status", status });
        App.toast("状态已切换为" + App.statusText(status), "ok");
      } catch (err) { App.toast(err.message, "err"); }
    });

    $("tabs").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-status]");
      if (!btn) return;
      state.tab = btn.dataset.status;
      document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b === btn));
      renderList();
    });

    let searchTimer = null;
    $("search").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.search = $("search").value.trim();
        refresh();
      }, 250);
    });

    $("chipUnread").addEventListener("click", () => {
      state.unreadOnly = !state.unreadOnly;
      $("chipUnread").classList.toggle("on", state.unreadOnly);
      $("chipUnread").setAttribute("aria-pressed", String(state.unreadOnly));
      refresh();
    });

    $("btnBack").addEventListener("click", () => {
      document.body.classList.remove("conv-open");
    });

    $("convList").addEventListener("click", (e) => {
      const card = e.target.closest(".conv");
      if (card) openConversation(Number(card.dataset.id));
    });

    $("btnSend").addEventListener("click", sendMessage);
    $("agentInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage();
      }
    });
    $("agentInput").addEventListener("input", () => {
      const el = $("agentInput");
      el.style.height = "auto";
      el.style.height = Math.min(el.scrollHeight, 140) + "px";
      if (state.current) {
        const now = Date.now();
        if (now - state.lastTypingAt > 2500 && state.socket && state.socket.isOpen) {
          state.lastTypingAt = now;
          state.socket.send({ type: "typing", conversation_id: state.current.id });
        }
      }
    });

    $("btnQr").addEventListener("click", () => $("qrPanel").classList.toggle("open"));
    $("btnQrManage").addEventListener("click", openQuickManager);
    $("btnImg").addEventListener("click", () => $("fileInput").click());
    $("fileInput").addEventListener("change", uploadImage);
    $("chatActions").addEventListener("click", handleAction);
    $("convInfo").addEventListener("click", (e) => {
      if (e.target.closest("#btnNote")) editNote();
    });
  }

  /* ------------------------------------------------------------------ */
  /* data                                                                */
  /* ------------------------------------------------------------------ */
  const STATUSES = ["active", "queued", "closed"];

  async function refresh() {
    try {
      const results = await Promise.all(
        STATUSES.map((status) =>
          App.api("/api/conversations?status=" + status +
            "&limit=80" +
            (state.search ? "&keyword=" + encodeURIComponent(state.search) : "") +
            (state.unreadOnly ? "&unread=1" : ""))
        )
      );
      STATUSES.forEach((status, i) => { state.lists[status] = results[i].conversations || []; });
      $("cActive").textContent = state.lists.active.length;
      $("cQueued").textContent = state.lists.queued.length;
      $("cClosed").textContent = state.lists.closed.length;
      renderList();
      updateTitle();
      if (state.current) {
        const fresh = state.lists[statusOf(state.current.id)];
        if (fresh) {
          const found = [...state.lists.active, ...state.lists.queued, ...state.lists.closed]
            .find((c) => c.id === state.current.id);
          if (found) {
            const wasClosed = state.current.status === "closed";
            state.current = Object.assign({}, state.current, found);
            renderHeader();
            if (!wasClosed && state.current.status === "closed") {
              $("composer").hidden = true;
              App.toast("会话已结束", "");
            }
          }
        }
      }
    } catch (err) {
      if (err.status === 401) return showLogin("登录状态已失效，请重新登录");
      App.toast(err.message, "err");
    }
  }

  function statusOf(cid) {
    for (const key of STATUSES) {
      if (state.lists[key].some((c) => c.id === cid)) return key;
    }
    return "closed";
  }

  function scheduleRefresh() {
    clearTimeout(state.refreshTimer);
    state.refreshTimer = setTimeout(refresh, 260);
  }

  function updateTitle() {
    const unread = state.lists.active.reduce((sum, c) => sum + (c.unread_agent || 0), 0) +
      state.lists.queued.length;
    document.title = (unread ? "(" + unread + ") " : "") + "客服工作台 · OpenKefu";
  }

  async function loadAgents() {
    try {
      const data = await App.api("/api/agents");
      state.agents = data.agents || [];
    } catch (e) { /* non-admin accounts may still list agents in this build */ }
  }

  async function loadQuickReplies() {
    try {
      const data = await App.api("/api/quick-replies");
      state.quickReplies = data.quick_replies || [];
      renderQuickReplies();
    } catch (e) { /* ignore */ }
  }

  /* ------------------------------------------------------------------ */
  /* rendering                                                           */
  /* ------------------------------------------------------------------ */
  function renderList() {
    const rows = state.lists[state.tab] || [];
    const host = $("convList");
    if (!rows.length) {
      host.innerHTML = '<div class="empty">' +
        (state.tab === "queued" ? "暂无排队会话" : state.tab === "active" ? "暂无进行中的会话" : "暂无历史会话") +
        "</div>";
      return;
    }
    host.innerHTML = rows.map((c) => {
      const name = c.visitor_name || "访客";
      const preview = c.last_message
        ? (c.last_kind === "image" ? "[图片]" : c.last_message)
        : "（暂无消息）";
      const mine = c.last_sender === "agent";
      return '<div class="conv' + (state.current && state.current.id === c.id ? " active" : "") +
        '" data-id="' + c.id + '">' +
        '<div class="avatar" style="background:' + App.colorFor(name) + '">' + App.esc(App.initials(name)) + "</div>" +
        '<div class="conv-main">' +
        '<div class="conv-top"><span class="conv-name">' + App.esc(name) + "</span>" +
        '<span class="conv-time">' + App.timeAgo(c.last_message_at) + "</span></div>" +
        '<div class="conv-sub"><span class="conv-preview">' +
        (mine ? "<span class='muted'>我：</span>" : "") + App.esc(preview) + "</span>" +
        (c.status === "active" && c.unread_agent > 0
          ? '<span class="unread">' + c.unread_agent + "</span>"
          : c.status === "queued"
            ? '<span class="tag queued">待接入</span>'
            : c.status === "active"
              ? '<span class="tag active">进行中</span>'
              : "") +
        "</div></div></div>";
    }).join("");
  }

  function renderHeader() {
    const c = state.current;
    if (!c) {
      $("curName").textContent = "未选择会话";
      $("curSub").textContent = "从左侧选择一个会话开始";
      $("curAvatar").textContent = "?";
      $("curAvatar").style.background = "#94a3b8";
      $("chatActions").innerHTML = "";
      $("composer").hidden = true;
      $("messages").hidden = true;
      $("chatEmpty").hidden = false;
      document.body.classList.remove("conv-open");
      return;
    }
    $("curName").textContent = c.visitor_name || "访客";
    $("curAvatar").textContent = App.initials(c.visitor_name || "访");
    $("curAvatar").style.background = App.colorFor(c.visitor_name || "访");
    const statusLabel = c.status === "active" ? "进行中" : c.status === "queued" ? "等待接入" : "已结束";
    const mine = !c.agent_id || (state.me && c.agent_id === state.me.id) ||
      (state.me && state.me.role === "admin");
    const agentLabel = c.agent_name
      ? (c.agent_name.indexOf("客服") === 0 ? c.agent_name : "客服 " + c.agent_name)
      : "";
    $("curSub").textContent = "#" + c.id + " · " + statusLabel +
      (agentLabel ? " · " + agentLabel : "") +
      (!mine ? " · 当前由" + (agentLabel || "其他客服") + "接待" : "");
    $("curSub").title = $("curSub").textContent;
    $("chatEmpty").hidden = true;
    $("messages").hidden = false;
    $("composer").hidden = c.status === "closed" || !mine;
    if (!mine) $("agentInput").placeholder = "其他客服接待中，转接后可回复";

    const actions = [];
    if (c.status === "queued" && mine) {
      actions.push('<button class="btn primary sm" data-action="accept">接入会话</button>');
    }
    if (c.status !== "closed") {
      actions.push('<button class="btn sm" data-action="transfer">转接</button>');
      actions.push('<button class="btn danger sm" data-action="close">结束会话</button>');
    } else {
      actions.push('<span class="badge gray">会话已结束</span>');
    }
    $("chatActions").innerHTML = actions.join("");
    document.body.classList.add("conv-open");
  }

  function bubble(message) {
    if (message.sender_type === "system" || message.kind === "system") {
      return '<div class="msg system"><div class="bubble">' + App.esc(message.content) + "</div></div>";
    }
    const mine = message.sender_type === "agent" &&
      (!message.sender_id || !state.me || message.sender_id === state.me.id);
    const name = message.sender_name ||
      (message.sender_type === "visitor" ? "访客" : message.sender_type === "bot" ? "智能助手" : "客服");
    const body = message.kind === "image"
      ? '<img src="' + App.esc(message.content) + '" alt="图片消息" loading="lazy">'
      : App.esc(message.content);
    const deliveryFailed = message.failed || message.delivery_status === "failed";
    return '<div class="msg ' + (mine ? "mine" : "theirs") + (message.pending ? " pending" : "") + '">' +
      (mine ? "" : '<div class="avatar" style="background:' + App.colorFor(name) + '">' +
        App.esc(App.initials(name)) + "</div>") +
      '<div><div class="bubble">' + body + "</div>" +
      '<div class="meta">' + App.esc(name) + " · " + App.fmtTime(message.created_at) +
      (deliveryFailed ? ' · <span class="failed">企业微信发送失败</span>' +
        ' <button class="link-btn" data-retry="' + message.id + '">重试</button>' : "") +
      (message.delivery_error && deliveryFailed ? '<div class="failed">' + App.esc(message.delivery_error) + "</div>" : "") +
      "</div></div></div>";
  }

  function renderMessages() {
    const host = $("messages");
    if (!state.messages.length) {
      host.innerHTML = '<div class="chat-hint">还没有消息</div>';
      return;
    }
    let lastDay = "";
    const rows = [];
    for (const m of state.messages) {
      const day = new Date((m.created_at || 0) * 1000).toDateString();
      if (day !== lastDay) {
        lastDay = day;
        const d = new Date((m.created_at || 0) * 1000);
        rows.push('<div class="day-divider">' +
          (new Date().toDateString() === day ? "今天" : d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate()) +
          "</div>");
      }
      rows.push(bubble(m));
    }
    host.innerHTML = rows.join("");
    host.querySelectorAll("[data-retry]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const data = await App.api("/api/conversations/" + state.current.id + "/messages/" + btn.dataset.retry + "/retry", { method: "POST" });
          const index = state.messages.findIndex((m) => m.id === data.message.id);
          if (index >= 0) state.messages[index] = data.message;
          renderMessages();
          App.toast(data.message.delivery_status === "sent" ? "已重新发送" : "仍未发送成功", data.message.delivery_status === "sent" ? "ok" : "err");
        } catch (err) { App.toast(err.message, "err"); btn.disabled = false; }
      }));
    const box = $("chatScroll");
    box.scrollTop = box.scrollHeight;
  }

  function renderInfo() {
    const c = state.current;
    if (!c) {
      $("visitorInfo").innerHTML = '<div class="empty" style="padding:16px 0">暂无数据</div>';
      $("convInfo").innerHTML = '<div class="empty" style="padding:16px 0">暂无数据</div>';
      return;
    }
    $("visitorInfo").innerHTML =
      row("访客", c.visitor_name) +
      row("访客 ID", "#" + c.visitor_id) +
      row("接入渠道", String(c.source || "").startsWith("wecom:") ? "企业微信群聊 / 单聊" : "网站在线客服") +
      row("IP", c.visitor_ip || "—") +
      row("首次访问", App.fmtDateTime(c.visitor_first_seen)) +
      row("来源页", c.visitor_referer || "直接访问") +
      row("浏览器", shorten(c.visitor_ua || "—", 46));

    $("convInfo").innerHTML =
      row("会话 ID", "#" + c.id) +
      row("状态", App.statusText(c.status)) +
      row("接待客服", c.agent_name || "未分配") +
      row("创建时间", App.fmtDateTime(c.created_at)) +
      row("接入时间", App.fmtDateTime(c.accepted_at)) +
      (c.closed_at ? row("结束时间", App.fmtDateTime(c.closed_at)) : "") +
      (c.rating
        ? row("满意度", '<span class="rating-stars">' + "★".repeat(c.rating) + "</span> " + c.rating + ".0")
        : "") +
      (c.rating_comment ? row("评价内容", c.rating_comment) : "") +
      '<div class="note-box"><div class="note-head"><span>会话备注</span>' +
      '<button class="btn ghost sm" id="btnNote">' + (c.note ? "编辑" : "添加") + "</button></div>" +
      '<div class="note-text">' + (c.note ? App.esc(c.note) : '<span class="muted">仅内部可见，不会发送给访客</span>') +
      "</div></div>";
  }

  function editNote() {
    const c = state.current;
    if (!c) return;
    const modal = App.openModal("会话备注 #" + c.id,
      '<div class="field"><label>备注内容</label>' +
      '<textarea id="noteInput" rows="4" maxlength="1000" placeholder="例如：高意向客户，周五回访">' +
      App.esc(c.note || "") + "</textarea></div>",
      '<button class="btn" data-close>取消</button><button class="btn primary" id="btnSaveNote">保存</button>');
    modal.querySelector("#btnSaveNote").addEventListener("click", async () => {
      const note = modal.querySelector("#noteInput").value;
      try {
        const res = await App.api("/api/conversations/" + c.id + "/note", {
          method: "PATCH", body: { note },
        });
        state.current = Object.assign({}, state.current, res.conversation);
        App.closeModal();
        renderInfo();
        App.toast("备注已保存", "ok");
      } catch (err) { App.toast(err.message, "err"); }
    });
  }

  function row(key, value) {
    return '<div class="info-row"><span class="k">' + App.esc(key) +
      '</span><span class="v">' + (String(value).indexOf("<span") === 0 ? value : App.esc(value)) + "</span></div>";
  }

  function shorten(text, max) {
    const s = String(text || "");
    return s.length > max ? s.slice(0, max) + "…" : s;
  }

  function renderQuickReplies() {
    const mini = $("qrMini");
    if (!state.quickReplies.length) {
      mini.innerHTML = '<div class="empty" style="padding:16px 0">暂无快捷回复</div>';
      $("qrList").innerHTML = '<div class="empty">暂无快捷回复，可在管理后台添加</div>';
      return;
    }
    mini.innerHTML = state.quickReplies.slice(0, 4).map((q) =>
      '<div class="info-row"><span class="k">' + App.esc(q.title) +
      '</span><span class="v">' + App.esc(shorten(q.content, 16)) + "</span></div>").join("");
    $("qrList").innerHTML = state.quickReplies.map((q, i) =>
      '<div class="qr-item" data-index="' + i + '"><div class="t">' + App.esc(q.title) +
      '</div><div class="c">' + App.esc(q.content) + "</div></div>").join("");
    $("qrList").querySelectorAll(".qr-item").forEach((el) => {
      el.addEventListener("click", () => {
        const item = state.quickReplies[Number(el.dataset.index)];
        const input = $("agentInput");
        input.value = item.content;
        input.focus();
        $("qrPanel").classList.remove("open");
      });
    });
  }

  function openQuickManager() {
    const isAdmin = state.me && state.me.role === "admin";
    const canDelete = (q) =>
      isAdmin || (q.agent_id !== null && q.agent_id === state.me.id);

    const list = state.quickReplies.length
      ? state.quickReplies.map((q) =>
          '<div class="qr-manage-row"><div class="qr-manage-main"><div class="t">' +
          App.esc(q.title) + ' <span class="badge ' + (q.agent_id ? "blue" : "gray") + '">' +
          (q.agent_id ? "我的" : "公共") + "</span></div>" +
          '<div class="s">' + App.esc(q.content) + "</div></div>" +
          (canDelete(q)
            ? '<button class="btn ghost sm" data-qrdel="' + q.id + '">删除</button>'
            : "") + "</div>").join("")
      : '<div class="empty" style="padding:12px 0">暂无话术</div>';

    const body =
      '<div class="field"><label>新增个人话术（仅自己可见）</label>' +
      '<input type="text" id="qmTitle" placeholder="标题，如：催付话术" maxlength="64"></div>' +
      '<div class="field" style="margin-top:10px"><textarea id="qmContent" rows="2" ' +
      'placeholder="话术内容" maxlength="2000"></textarea></div>' +
      '<div class="filter-row" style="margin-top:10px">' +
      '<button class="btn primary sm" id="qmAdd">添加</button>' +
      (isAdmin ? '<label class="muted small" style="display:flex;gap:6px;align-items:center">' +
        '<input type="checkbox" id="qmPublic"> 作为公共话术（全员可用）</label>' : "") +
      "</div>" +
      '<h4 style="margin:18px 0 8px;font-size:13px;color:var(--text-2)">全部话术</h4>' +
      '<div class="qr-manage-list">' + list + "</div>";

    const modal = App.openModal("快捷回复管理", body);

    modal.querySelector("#qmAdd").addEventListener("click", async () => {
      const title = modal.querySelector("#qmTitle").value.trim();
      const content = modal.querySelector("#qmContent").value.trim();
      if (!title || !content) return App.toast("请填写标题与内容", "err");
      const pub = isAdmin && modal.querySelector("#qmPublic") && modal.querySelector("#qmPublic").checked;
      try {
        await App.api("/api/quick-replies", {
          method: "POST",
          body: { title, content, scope: pub ? "public" : "personal" },
        });
        App.closeModal();
        App.toast("话术已添加", "ok");
        await loadQuickReplies();
      } catch (err) { App.toast(err.message, "err"); }
    });

    modal.querySelectorAll("[data-qrdel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await App.api("/api/quick-replies/" + btn.dataset.qrdel, { method: "DELETE" });
          App.closeModal();
          App.toast("已删除", "ok");
          await loadQuickReplies();
        } catch (err) { App.toast(err.message, "err"); }
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* conversation actions                                                */
  /* ------------------------------------------------------------------ */
  async function openConversation(cid) {
    try {
      const data = await App.api("/api/conversations/" + cid);
      state.current = data.conversation;
      state.messages = data.messages || [];
      renderHeader();
      renderMessages();
      renderInfo();
      renderList();
      if (state.socket) state.socket.send({ type: "read", conversation_id: cid });
      $("agentInput").focus();
    } catch (err) {
      App.toast(err.message, "err");
    }
  }

  async function sendMessage() {
    const input = $("agentInput");
    const text = input.value.trim();
    if (!text || !state.current) return;
    input.value = "";
    input.style.height = "auto";

    const clientId = "a" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const temp = {
      id: "tmp-" + clientId,
      client_msg_id: clientId,
      conversation_id: state.current.id,
      sender_type: "agent",
      sender_id: state.me.id,
      sender_name: state.me.display_name,
      kind: "text",
      content: text,
      created_at: Math.floor(Date.now() / 1000),
      pending: true,
    };
    state.messages.push(temp);
    renderMessages();

    const sent = state.socket && state.socket.isOpen &&
      state.socket.send({ type: "message", conversation_id: state.current.id, content: text, client_msg_id: clientId });

    if (!sent) {
      try {
        const res = await App.api("/api/conversations/" + state.current.id + "/messages", {
          method: "POST",
          body: { content: text, client_msg_id: clientId },
        });
        applyMessage(res.message);
      } catch (err) {
        temp.pending = false;
        temp.failed = true;
        renderMessages();
        App.toast(err.message, "err");
      }
    }
  }

  function applyMessage(message) {
    if (!state.current || message.conversation_id !== state.current.id) return;
    const key = message.client_msg_id || message.id;
    const idx = state.messages.findIndex((m) => (m.client_msg_id || m.id) === key);
    if (idx >= 0) state.messages[idx] = Object.assign({}, state.messages[idx], message, { pending: false });
    else state.messages.push(message);
    state.messages.sort((a, b) => (a.id && b.id ? a.id - b.id : (a.created_at || 0) - (b.created_at || 0)));
    renderMessages();
  }

  async function uploadImage(event) {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (!file || !state.current) return;
    if (file.size > 5 * 1024 * 1024) return App.toast("图片不能超过 5MB", "err");
    try {
      const res = await fetch("/api/upload?token=" + encodeURIComponent(App.token), {
        method: "POST",
        headers: { "Content-Type": file.type },
        body: file,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "上传失败");
      const sent = state.socket && state.socket.isOpen &&
        state.socket.send({
          type: "message", conversation_id: state.current.id,
          content: data.url, kind: "image",
          client_msg_id: "i" + Date.now().toString(36),
        });
      if (!sent) {
        const r = await App.api("/api/conversations/" + state.current.id + "/messages", {
          method: "POST",
          body: { content: data.url, kind: "image" },
        });
        applyMessage(r.message);
      }
    } catch (err) {
      App.toast(err.message, "err");
    }
  }

  async function handleAction(event) {
    const btn = event.target.closest("button[data-action]");
    if (!btn || !state.current) return;
    const action = btn.dataset.action;
    const cid = state.current.id;

    if (action === "accept") {
      btn.disabled = true;
      try {
        const res = await App.api("/api/conversations/" + cid + "/accept", { method: "POST" });
        state.current = res.conversation;
        renderHeader(); renderInfo();
        await openConversation(cid);
        await refresh();
        App.toast("已接入会话", "ok");
      } catch (err) { App.toast(err.message, "err"); btn.disabled = false; }
      return;
    }

    if (action === "close") {
      if (!confirm("确认结束当前会话？访客将看到结束提示并可评价。")) return;
      try {
        await App.api("/api/conversations/" + cid + "/close", { method: "POST" });
        await openConversation(cid);
        await refresh();
      } catch (err) { App.toast(err.message, "err"); }
      return;
    }

    if (action === "transfer") {
      const others = state.agents.filter((a) => a.id !== state.me.id);
      const online = others.filter((a) => a.status !== "offline");
      const offline = others.filter((a) => a.status === "offline");

      const rowFor = (o) => {
        const isOffline = o.status === "offline";
        const count = o.active_count ? " · 当前 " + o.active_count + " 个会话" : "";
        return '<div class="transfer-row' + (isOffline ? " off" : "") + '">' +
          '<div class="avatar" style="background:' + (o.color || "#94a3b8") + '">' +
          App.esc(App.initials(o.display_name)) + "</div>" +
          '<div class="transfer-main"><div class="t">' + App.esc(o.display_name) + "</div>" +
          '<div class="s">' + App.statusText(o.status) + count + "</div></div>" +
          (isOffline
            ? '<span class="badge gray">离线</span>'
            : '<button class="btn sm" data-transfer="' + o.id + '">转接</button>') +
          "</div>";
      };

      const html =
        '<p class="muted small" style="margin:0 0 10px">' +
        "转接后该会话的后续消息由新客服接待，历史记录完整保留。</p>" +
        '<div class="transfer-row queue"><div class="transfer-main">' +
        '<div class="t">退回公共排队</div><div class="s">等待任意在线客服接入</div></div>' +
        '<button class="btn sm" data-transfer="0">退回</button></div>' +
        (online.length ? '<div class="transfer-group">在线坐席</div>' + online.map(rowFor).join("") : "") +
        (offline.length
          ? '<div class="transfer-group">离线坐席（不可转接）</div>' + offline.map(rowFor).join("")
          : "") +
        (!online.length ? '<p class="muted small">当前没有其他在线坐席，可先退回排队。</p>' : "");

      const modal = App.openModal("转接会话 #" + cid, html);
      modal.addEventListener("click", async (e) => {
        const b = e.target.closest("button[data-transfer]");
        if (!b) return;
        b.disabled = true;
        try {
          await App.api("/api/conversations/" + cid + "/transfer", {
            method: "POST", body: { agent_id: Number(b.dataset.transfer) },
          });
          App.closeModal();
          document.body.classList.remove("conv-open");
          state.current = null;
          renderHeader();
          await refresh();
          App.toast(Number(b.dataset.transfer) === 0 ? "已退回排队" : "已转接", "ok");
        } catch (err) { App.toast(err.message, "err"); b.disabled = false; }
      });
    }
  }

  /* ------------------------------------------------------------------ */
  /* websocket                                                           */
  /* ------------------------------------------------------------------ */
  function bindSocket() {
    if (state.socket) state.socket.close();
    state.socket = App.connect(App.wsUrl("/ws/agent", { token: App.token }), {
      onopen: () => { $("connState").textContent = "● 实时连接正常"; },
      onclose: () => { $("connState").textContent = "○ 连接断开，正在重连…"; },
      onmessage: (data) => {
        if (data.type === "ready") {
          state.me = data.agent || state.me;
          renderMe();
        } else if (data.type === "message") {
          if (state.current && data.message.conversation_id === state.current.id) {
            applyMessage(data.message);
            if (state.current.status === "closed") {
              state.current = Object.assign({}, state.current, { status: "closed" });
            }
            state.socket.send({ type: "read", conversation_id: state.current.id });
          }
          scheduleRefresh();
        } else if (data.type === "conversation:new") {
          App.toast("有新的访客会话", "");
          scheduleRefresh();
        } else if (data.type === "lead") {
          App.toast("收到新的访客留言", "ok");
          scheduleRefresh();
        } else if (data.type === "conversation:update" || data.type === "conversation") {
          scheduleRefresh();
        } else if (data.type === "presence") {
          loadAgents();
        } else if (data.type === "typing" && data.who === "visitor" && state.current &&
          data.conversation_id === state.current.id) {
          $("curSub").textContent = "对方正在输入…";
          clearTimeout(state.typingTimer);
          state.typingTimer = setTimeout(() => { if (state.current) renderHeader(); }, 2800);
        } else if (data.type === "error") {
          App.toast(data.detail || "操作失败", "err");
        }
      },
    });
  }

  boot();
})();
