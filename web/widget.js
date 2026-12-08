/*!
 * OpenKefu embeddable widget
 * Usage:
 *   <script>window.OpenKefuConfig={siteName:"在线客服",color:"#2563eb",position:"right"}</script>
 *   <script src="https://your-host/widget.js" async></script>
 */
(function () {
  "use strict";
  if (window.__openkefuWidgetLoaded) return;
  window.__openkefuWidgetLoaded = true;

  var script = document.currentScript;
  var origin = script ? new URL(script.src, window.location.href).origin : window.location.origin;

  var cfg = Object.assign(
    {
      siteName: "在线客服",
      subtitle: "有问题？点这里咨询",
      color: "#2563eb",
      position: "right",
      offsetX: 24,
      offsetY: 24,
      width: 384,
      height: 620,
    },
    window.OpenKefuConfig || {}
  );

  var isLeft = cfg.position === "left";
  var edge = isLeft ? "left" : "right";

  var host = document.createElement("div");
  host.setAttribute("data-openkefu", "widget");
  host.style.cssText =
    "position:fixed;z-index:2147483000;" + edge + ":" + cfg.offsetX + "px;" +
    "bottom:" + cfg.offsetY + "px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI'," +
    "'PingFang SC','Microsoft YaHei',sans-serif;";

  var panel = document.createElement("div");
  panel.style.cssText =
    "position:absolute;bottom:72px;" + edge + ":0;width:" + cfg.width + "px;height:" + cfg.height +
    "px;max-width:calc(100vw - 32px);max-height:calc(100vh - 110px);background:#fff;" +
    "border-radius:16px;box-shadow:0 28px 60px rgba(15,23,42,.24),0 2px 8px rgba(15,23,42,.08);" +
    "overflow:hidden;opacity:0;transform:translateY(12px) scale(.98);pointer-events:none;" +
    "transition:opacity .18s ease,transform .18s ease;transform-origin:bottom " + edge + ";";

  var frame = document.createElement("iframe");
  frame.title = cfg.siteName;
  frame.src = origin + "/visitor?embed=1&source=" + encodeURIComponent(window.location.href);
  frame.style.cssText = "width:100%;height:100%;border:0;display:block;background:#fff;";
  frame.setAttribute("allow", "clipboard-write");
  panel.appendChild(frame);

  var bubble = document.createElement("div");
  bubble.textContent = "1";
  bubble.style.cssText =
    "position:absolute;top:-3px;right:-3px;min-width:18px;height:18px;padding:0 5px;" +
    "border-radius:9px;background:#ef4444;color:#fff;font-size:11px;font-weight:600;" +
    "line-height:18px;text-align:center;display:none;box-shadow:0 0 0 2px #fff;";

  var label = document.createElement("div");
  label.textContent = cfg.subtitle;
  label.style.cssText =
    "position:absolute;bottom:14px;" + (isLeft ? "left:72px;" : "right:72px;") +
    "white-space:nowrap;background:#fff;color:#334155;font-size:12.5px;line-height:1;" +
    "padding:9px 13px;border-radius:10px;box-shadow:0 6px 18px rgba(15,23,42,.12);" +
    "opacity:1;transition:opacity .2s ease;pointer-events:none;";

  var launcher = document.createElement("button");
  launcher.type = "button";
  launcher.setAttribute("aria-label", "打开在线客服");
  launcher.style.cssText =
    "position:relative;width:56px;height:56px;border-radius:50%;border:none;cursor:pointer;" +
    "background:" + cfg.color + ";color:#fff;display:grid;place-items:center;" +
    "box-shadow:0 10px 24px rgba(15,23,42,.22);transition:transform .16s ease,box-shadow .16s ease;" +
    "outline:none;padding:0;";

  var iconOpen =
    '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M21 11.5a8.4 8.4 0 0 1-8.5 8.4H7l-4 3v-6a8.4 8.4 0 1 1 18-5.4z"/>' +
    '<path d="M8.5 11.5h7M8.5 8.5h4"/></svg>';
  var iconClose =
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2.1" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';

  launcher.innerHTML = iconOpen;
  launcher.appendChild(bubble);

  var open = false;

  function setOpen(next) {
    open = next;
    panel.style.opacity = open ? "1" : "0";
    panel.style.transform = open ? "translateY(0) scale(1)" : "translateY(12px) scale(.98)";
    panel.style.pointerEvents = open ? "auto" : "none";
    launcher.innerHTML = open ? iconClose : iconOpen;
    if (open) {
      launcher.appendChild(bubble);
      bubble.style.display = "none";
      label.style.opacity = "0";
      launcher.setAttribute("aria-label", "关闭在线客服");
    } else {
      launcher.setAttribute("aria-label", "打开在线客服");
    }
  }

  launcher.addEventListener("click", function () { setOpen(!open); });
  launcher.addEventListener("mouseenter", function () {
    launcher.style.transform = "translateY(-2px)";
    launcher.style.boxShadow = "0 14px 30px rgba(15,23,42,.28)";
  });
  launcher.addEventListener("mouseleave", function () {
    launcher.style.transform = "translateY(0)";
    launcher.style.boxShadow = "0 10px 24px rgba(15,23,42,.22)";
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && open) setOpen(false);
  });

  window.addEventListener("message", function (event) {
    if (event.origin !== origin || !event.data) return;
    if (event.data.type === "openkefu:close") setOpen(false);
    if (event.data.type === "openkefu:unread" && !open) {
      bubble.textContent = String(event.data.count || 1);
      bubble.style.display = "block";
    }
  });

  var mobile = window.matchMedia("(max-width: 520px)");
  function applyResponsive() {
    if (mobile.matches) {
      panel.style.width = "100vw";
      panel.style.height = "100vh";
      panel.style.maxWidth = "100vw";
      panel.style.maxHeight = "100vh";
      panel.style.borderRadius = "0";
      panel.style.bottom = "0";
      panel.style[edge] = "0";
      host.style.bottom = "0";
      host.style[edge] = "0";
    } else {
      panel.style.width = cfg.width + "px";
      panel.style.height = cfg.height + "px";
      panel.style.maxWidth = "calc(100vw - 32px)";
      panel.style.maxHeight = "calc(100vh - 110px)";
      panel.style.borderRadius = "16px";
      panel.style.bottom = "72px";
      panel.style[edge] = "0";
      host.style.bottom = cfg.offsetY + "px";
      host.style[edge] = cfg.offsetX + "px";
    }
  }
  applyResponsive();
  if (mobile.addEventListener) mobile.addEventListener("change", applyResponsive);

  host.appendChild(panel);
  host.appendChild(label);
  host.appendChild(launcher);
  document.body.appendChild(host);

  setTimeout(function () {
    if (!open) label.style.opacity = "1";
  }, 1600);
})();
