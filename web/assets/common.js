/* OpenKefu — shared client helpers */
window.App = (function () {
  const TOKEN_KEY = "kefu_agent_token";

  const state = { token: localStorage.getItem(TOKEN_KEY) || "" };

  async function api(path, options = {}) {
    const opts = Object.assign({ method: "GET" }, options);
    const headers = Object.assign({}, opts.headers || {});
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string") {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    if (state.token && !opts.noAuth) headers.Authorization = "Bearer " + state.token;
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    if (res.status === 401) {
      const err = new Error("登录已失效");
      err.status = 401;
      throw err;
    }
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
    if (!res.ok) {
      const err = new Error((data && data.detail) || "请求失败 (" + res.status + ")");
      err.status = res.status;
      throw err;
    }
    return data;
  }

  async function download(path, filename) {
    const headers = {};
    if (state.token) headers.Authorization = "Bearer " + state.token;
    const res = await fetch(path, { headers });
    if (!res.ok) {
      const err = new Error("下载失败 (" + res.status + ")");
      err.status = res.status;
      throw err;
    }
    const blob = await res.blob();
    const disposition = res.headers.get("Content-Disposition") || "";
    const match = /filename="?([^";]+)"?/i.exec(disposition);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || (match ? match[1] : "download");
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  function setToken(token) {
    state.token = token || "";
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  }

  function toast(message, type) {
    let host = document.getElementById("toast-host");
    if (!host) {
      host = document.createElement("div");
      host.id = "toast-host";
      document.body.appendChild(host);
    }
    const el = document.createElement("div");
    el.className = "toast" + (type ? " " + type : "");
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function pad(n) { return n < 10 ? "0" + n : "" + n; }

  function fmtTime(ts) {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    return pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function fmtDateTime(ts) {
    if (!ts) return "—";
    const d = new Date(ts * 1000);
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function timeAgo(ts) {
    if (!ts) return "";
    const diff = Math.floor(Date.now() / 1000) - ts;
    if (diff < 60) return "刚刚";
    if (diff < 3600) return Math.floor(diff / 60) + " 分钟前";
    if (diff < 86400) return Math.floor(diff / 3600) + " 小时前";
    if (diff < 86400 * 7) return Math.floor(diff / 86400) + " 天前";
    return fmtDateTime(ts).slice(5, 10);
  }

  function initials(name) {
    const text = String(name || "?").replace(/^访客\s*/, "").trim();
    return text.slice(0, 1).toUpperCase() || "?";
  }

  const COLORS = ["#2563eb", "#0d9488", "#7c3aed", "#db2777", "#ea580c", "#0891b2"];
  function colorFor(seed) {
    const s = String(seed || "");
    let h = 0;
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 997;
    return COLORS[h % COLORS.length];
  }

  function statusText(status) {
    return { online: "在线", busy: "忙碌", offline: "离线", queued: "排队中", active: "进行中", closed: "已结束" }[status] || status;
  }

  function openModal(title, bodyHtml, footerHtml) {
    closeModal();
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.id = "modal-mask";
    mask.innerHTML =
      '<div class="modal"><header><h3>' + esc(title) + '</h3>' +
      '<button class="btn ghost sm" data-close>关闭</button></header>' +
      '<div class="body">' + bodyHtml + "</div>" +
      (footerHtml ? "<footer>" + footerHtml + "</footer>" : "") + "</div>";
    mask.addEventListener("click", (e) => {
      if (e.target === mask || e.target.hasAttribute("data-close")) closeModal();
    });
    document.body.appendChild(mask);
    return mask;
  }

  function closeModal() {
    const el = document.getElementById("modal-mask");
    if (el) el.remove();
  }

  /* WebSocket with heartbeat + exponential backoff reconnect */
  function connect(url, handlers) {
    const ctl = { ws: null, closed: false, retry: 0, timer: null, hb: null };
    const open = () => {
      if (ctl.closed) return;
      const ws = new WebSocket(url);
      ctl.ws = ws;
      ws.onopen = () => {
        ctl.retry = 0;
        if (handlers.onopen) handlers.onopen();
        ctl.hb = setInterval(() => {
          if (ws.readyState === 1) ws.send(JSON.stringify({ type: "ping" }));
        }, 25000);
      };
      ws.onmessage = (event) => {
        let data;
        try { data = JSON.parse(event.data); } catch (e) { return; }
        if (data.type === "pong") return;
        if (handlers.onmessage) handlers.onmessage(data);
      };
      ws.onclose = () => {
        clearInterval(ctl.hb);
        if (ctl.closed) return;
        if (handlers.onclose) handlers.onclose();
        ctl.retry = Math.min(ctl.retry + 1, 6);
        const delay = Math.min(1000 * Math.pow(1.6, ctl.retry), 12000);
        ctl.timer = setTimeout(open, delay);
      };
      ws.onerror = () => {};
    };
    open();
    return {
      send(payload) {
        if (ctl.ws && ctl.ws.readyState === 1) {
          ctl.ws.send(JSON.stringify(payload));
          return true;
        }
        return false;
      },
      get isOpen() { return !!(ctl.ws && ctl.ws.readyState === 1); },
      close() {
        ctl.closed = true;
        clearInterval(ctl.hb);
        clearTimeout(ctl.timer);
        if (ctl.ws) ctl.ws.close();
      },
    };
  }

  function wsUrl(path, params) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const qs = new URLSearchParams(params || {}).toString();
    return proto + "//" + location.host + path + (qs ? "?" + qs : "");
  }

  return {
    api, download, setToken, get token() { return state.token; },
    toast, esc, fmtTime, fmtDateTime, timeAgo, initials, colorFor, statusText,
    openModal, closeModal, connect, wsUrl,
  };
})();
