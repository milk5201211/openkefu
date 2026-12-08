/* OpenKefu visitor client */
(function () {
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  const STORE_KEY = "kefu_visitor_token";

  const state = {
    token: localStorage.getItem(STORE_KEY) || "",
    conversation: null,
    messages: [],
    socket: null,
    typingTimer: null,
    lastTypingAt: 0,
    ratingShown: false,
    config: null,
    leadShown: false,
  };

  if (params.get("embed") === "1") document.body.classList.add("embed");

  /* ---------------- rendering ---------------- */
  function applyConfig(config) {
    if (!config) return;
    state.config = config;
    if (config.accent_color) {
      document.documentElement.style.setProperty("--accent", config.accent_color);
    }
    if (config.site_name) {
      $("siteName").textContent = config.site_name;
      document.title = config.site_name;
    }
    $("workHours").textContent = config.work_hours ? "服务时间 " + config.work_hours : "";
    syncLeadCard();
  }

  /** 只有在无人接待且会话尚未被客服接入时，才展示离线留言卡。 */
  function syncLeadCard() {
    const config = state.config || {};
    const conv = state.conversation;
    const shouldShow = config.accepting === false && (!conv || conv.status !== "active");
    if (shouldShow) {
      if (!state.leadShown) showLeadCard();
    } else {
      document.querySelectorAll(".lead-card").forEach((el) => el.remove());
    }
  }

  function renderStatus() {
    const c = state.conversation;
    const dot = $("statusDot");
    const text = $("statusText");
    const config = state.config || {};
    dot.className = "dot";
    if (!c) {
      text.textContent = "正在连接…";
      dot.classList.add("off");
    } else if (c.status === "active") {
      text.textContent = c.agent_name ? c.agent_name + " 正在为您服务" : "客服在线 · 为您服务中";
      dot.classList.add("on");
    } else if (c.status === "queued") {
      text.textContent = config.accepting === false ? "当前非服务时间，可留言" : "排队中，请稍候";
      dot.classList.add(config.accepting === false ? "off" : "busy");
    } else {
      text.textContent = "本次会话已结束";
      dot.classList.add("off");
    }
    syncLeadCard();
  }

  function bubble(message) {
    const mine = message.sender_type === "visitor";
    if (message.kind === "system" || message.sender_type === "system") {
      return '<div class="msg system"><div class="bubble">' + App.esc(message.content) + "</div></div>";
    }
    const name = message.sender_name ||
      (message.sender_type === "bot" ? "智能助手" : mine ? "我" : "客服");
    const body = message.kind === "image"
      ? '<img src="' + App.esc(message.content) + '" alt="图片消息" loading="lazy">'
      : App.esc(message.content);
    const avatar = mine
      ? ""
      : '<div class="avatar" style="background:' + App.colorFor(name) + '">' +
        App.esc(App.initials(name)) + "</div>";
    return '<div class="msg ' + (mine ? "mine" : "theirs") + (message.pending ? " pending" : "") +
      '" data-key="' + App.esc(message.client_msg_id || message.id) + '">' +
      avatar +
      '<div><div class="bubble">' + body + "</div>" +
      '<div class="meta">' + App.esc(name) + " · " + App.fmtTime(message.created_at) +
      (message.failed ? ' · <span class="failed">发送失败</span>' : "") +
      "</div></div></div>";
  }

  function renderMessages(scroll) {
    const host = $("messages");
    if (!state.messages.length) {
      host.innerHTML = '<div class="empty">还没有消息，发送第一条消息开始咨询吧</div>';
      return;
    }
    const rows = [];
    let lastDay = "";
    for (const m of state.messages) {
      const day = new Date((m.created_at || 0) * 1000).toDateString();
      if (day !== lastDay) {
        lastDay = day;
        const label = new Date((m.created_at || 0) * 1000);
        const today = new Date().toDateString() === day;
        rows.push('<div class="day-divider">' +
          (today ? "今天" : label.getMonth() + 1 + " 月 " + label.getDate() + " 日") +
          "</div>");
      }
      rows.push(bubble(m));
    }
    host.innerHTML = rows.join("");
    if (scroll !== false) scrollToBottom();
  }

  function scrollToBottom(force) {
    const body = $("chatBody");
    const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 160;
    if (force || nearBottom) body.scrollTop = body.scrollHeight;
  }

  function upsert(message) {
    const key = message.client_msg_id || message.id;
    const idx = state.messages.findIndex((m) => (m.client_msg_id || m.id) === key);
    if (idx >= 0) state.messages[idx] = Object.assign({}, state.messages[idx], message, { pending: false });
    else state.messages.push(message);
    state.messages.sort((a, b) => (a.created_at || 0) - (b.created_at || 0) || (a.id || 0) - (b.id || 0));
    renderMessages();
  }

  /* ---------------- transport ---------------- */
  function connect() {
    if (state.socket) state.socket.close();
    state.socket = App.connect(
      App.wsUrl("/ws/visitor", { token: state.token, conversation_id: state.conversation ? state.conversation.id : 0 }),
      {
        onopen: () => { $("connHint").textContent = "● 已连接"; },
        onclose: () => { $("connHint").textContent = "○ 重连中"; },
        onmessage: (data) => {
          if (data.type === "ready") {
            state.conversation = data.conversation;
            if (Array.isArray(data.messages)) {
              state.messages = data.messages;
              renderMessages();
            }
            applyConfig(data.config);
            renderStatus();
          } else if (data.type === "message") {
            if (data.message) {
              upsert(data.message);
              if (data.message.sender_type !== "visitor") {
                hideTyping();
                state.suppressTypingUntil = Date.now() + 1500;
              }
            }
            if (data.conversation) {
              state.conversation = data.conversation;
              renderStatus();
              maybeShowRating();
            }
            hideTyping();
          } else if (data.type === "conversation") {
            state.conversation = data.conversation;
            renderStatus();
            maybeShowRating();
          } else if (data.type === "typing" && data.who === "agent") {
            if (Date.now() > (state.suppressTypingUntil || 0)) showTyping();
          }
        },
      }
    );
  }

  function showTyping() {
    $("typing").hidden = false;
    scrollToBottom();
    clearTimeout(state.typingTimer);
    state.typingTimer = setTimeout(hideTyping, 3000);
  }
  function hideTyping() {
    $("typing").hidden = true;
    clearTimeout(state.typingTimer);
  }

  async function sendMessage(text, kind, url) {
    const content = (url || text || "").trim();
    if (!content) return;
    const clientId = "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    const temp = {
      id: "tmp-" + clientId,
      client_msg_id: clientId,
      conversation_id: state.conversation ? state.conversation.id : 0,
      sender_type: "visitor",
      sender_name: "我",
      kind: kind || "text",
      content: content,
      created_at: Math.floor(Date.now() / 1000),
      pending: true,
    };
    state.messages.push(temp);
    renderMessages(true);

    const delivered = state.socket && state.socket.isOpen &&
      state.socket.send({ type: "message", content: content, kind: temp.kind, client_msg_id: clientId });

    if (!delivered) {
      try {
        const res = await App.api("/api/visitor/message", {
          method: "POST",
          noAuth: true,
          body: { token: state.token, content: content, kind: temp.kind, client_msg_id: clientId },
        });
        upsert(res.message);
      } catch (err) {
        temp.pending = false;
        temp.failed = true;
        renderMessages(false);
        App.toast(err.message, "err");
      }
    }
  }

  /* ---------------- offline lead ---------------- */
  function showLeadCard() {
    if (state.leadShown || document.querySelector(".lead-card")) return;
    state.leadShown = true;

    const card = document.createElement("div");
    card.className = "rating-card lead-card";
    card.innerHTML =
      "<h4>客服暂时不在线</h4>" +
      "<p>留下联系方式，我们上线后第一时间联系您</p>" +
      '<input type="text" id="leadName" placeholder="您的称呼" maxlength="64">' +
      '<input type="text" id="leadContact" placeholder="手机号 / 微信 / 邮箱" maxlength="120">' +
      '<textarea id="leadContent" rows="2" placeholder="想咨询的问题（选填）" maxlength="2000"></textarea>' +
      '<div class="rating-actions"><button class="btn" id="btnLeadSkip">直接留言</button>' +
      '<button class="send-btn" id="btnLead">提交留言</button></div>';
    $("chatShell").appendChild(card);

    card.querySelector("#btnLeadSkip").addEventListener("click", () => card.remove());
    card.querySelector("#btnLead").addEventListener("click", async () => {
      const name = card.querySelector("#leadName").value.trim();
      const contact = card.querySelector("#leadContact").value.trim();
      const content = card.querySelector("#leadContent").value.trim() || "访客希望被联系";
      if (!name) return App.toast("请填写称呼", "err");
      if (!contact) return App.toast("请填写联系方式", "err");
      const btn = card.querySelector("#btnLead");
      btn.disabled = true;
      try {
        await App.api("/api/visitor/lead", {
          method: "POST", noAuth: true,
          body: { token: state.token, name, contact, content },
        });
        card.innerHTML = "<h4>留言已提交</h4><p>我们会在服务时间内尽快联系您，感谢等待。</p>";
      } catch (err) {
        btn.disabled = false;
        App.toast(err.message, "err");
      }
    });
  }

  /* ---------------- image lightbox ---------------- */
  function bindLightbox() {
    $("chatBody").addEventListener("click", (e) => {
      const img = e.target.closest(".msg .bubble img");
      if (!img) return;
      const mask = document.createElement("div");
      mask.className = "lightbox";
      mask.innerHTML = '<img src="' + App.esc(img.getAttribute("src")) + '" alt="查看大图">';
      mask.addEventListener("click", () => mask.remove());
      document.body.appendChild(mask);
    });
  }

  /* ---------------- rating ---------------- */
  function maybeShowRating() {
    const c = state.conversation;
    if (!c || c.status !== "closed" || c.rating || state.ratingShown) return;
    if (document.querySelector(".rating-card")) return;
    state.ratingShown = true;

    const card = document.createElement("div");
    card.className = "rating-card";
    card.innerHTML =
      "<h4>本次服务您还满意吗？</h4><p>您的评价会帮助我们做得更好</p>" +
      '<div class="stars">' + [1, 2, 3, 4, 5].map((i) =>
        '<button data-score="' + i + '" aria-label="' + i + ' 星">★</button>').join("") + "</div>" +
      '<textarea id="ratingComment" rows="2" placeholder="补充说明（选填）" maxlength="200"></textarea>' +
      '<div class="rating-actions"><button class="btn" id="btnSkip">跳过</button>' +
      '<button class="send-btn" id="btnRate">提交评价</button></div>';
    $("chatShell").appendChild(card);

    let score = 0;
    card.querySelectorAll(".stars button").forEach((btn) => {
      btn.addEventListener("click", () => {
        score = Number(btn.dataset.score);
        card.querySelectorAll(".stars button").forEach((b) =>
          b.classList.toggle("on", Number(b.dataset.score) <= score));
      });
    });
    card.querySelector("#btnSkip").addEventListener("click", () => card.remove());
    card.querySelector("#btnRate").addEventListener("click", async () => {
      if (!score) return App.toast("请先选择星级", "err");
      try {
        await App.api("/api/visitor/rating", {
          method: "POST",
          noAuth: true,
          body: { token: state.token, score: score, comment: card.querySelector("#ratingComment").value },
        });
        card.innerHTML =
          '<h4>感谢您的评价</h4><p>祝您生活愉快，欢迎随时再来咨询。</p>' +
          '<div class="rating-actions"><button class="send-btn" id="btnNew">开始新会话</button></div>';
        card.querySelector("#btnNew").addEventListener("click", () => newSession());
      } catch (err) {
        App.toast(err.message, "err");
      }
    });
  }

  async function newSession() {
    document.querySelectorAll(".rating-card").forEach((el) => el.remove());
    state.ratingShown = false;
    state.leadShown = false;
    try {
      const data = await App.api("/api/visitor/session", {
        method: "POST",
        noAuth: true,
        body: { token: state.token, referer: document.referrer, ua: navigator.userAgent },
      });
      state.conversation = data.conversation;
      state.messages = data.messages || [];
      applyConfig(data.config);
      renderStatus();
      renderMessages(true);
      connect();
    } catch (err) {
      App.toast(err.message, "err");
    }
  }

  /* ---------------- compose ---------------- */
  function autoGrow() {
    const el = $("input");
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 120) + "px";
  }

  function submit() {
    const el = $("input");
    const text = el.value.trim();
    if (!text) return;
    el.value = "";
    autoGrow();
    sendMessage(text, "text");
  }

  function bind() {
    $("btnSend").addEventListener("click", submit);
    $("input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        submit();
      }
    });
    $("input").addEventListener("input", () => {
      autoGrow();
      const now = Date.now();
      if (now - state.lastTypingAt > 2500 && state.socket && state.socket.isOpen) {
        state.lastTypingAt = now;
        state.socket.send({ type: "typing" });
      }
    });

    $("btnImage").addEventListener("click", () => $("fileInput").click());
    $("fileInput").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      e.target.value = "";
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) return App.toast("图片不能超过 5MB", "err");
      try {
        App.toast("正在上传…");
        const res = await fetch("/api/upload?token=" + encodeURIComponent(state.token), {
          method: "POST",
          headers: { "Content-Type": file.type },
          body: file,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "上传失败");
        sendMessage("", "image", data.url);
      } catch (err) {
        App.toast(err.message, "err");
      }
    });
    bindLightbox();
  }

  /* ---------------- boot ---------------- */
  async function init() {
    bind();
    try {
      const data = await App.api("/api/visitor/session", {
        method: "POST",
        noAuth: true,
        body: {
          token: state.token,
          referer: document.referrer,
          ua: navigator.userAgent,
          source: params.get("source") || "",
        },
      });
      state.token = data.token;
      localStorage.setItem(STORE_KEY, data.token);
      state.conversation = data.conversation;
      state.messages = data.messages || [];
      applyConfig(data.config);
      renderStatus();
      renderMessages(true);
      connect();
      maybeShowRating();
    } catch (err) {
      $("statusText").textContent = "连接失败，请刷新重试";
      App.toast(err.message, "err");
    }
  }

  init();
})();
