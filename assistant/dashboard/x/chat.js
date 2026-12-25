/* 对话页：打字问情况，助手用只读的工具看数据后回答。
 *
 * 只用对话自己的接口（/api/x/chat/…）。页面不写任何具体的工具、项目和设置：都由接口给。
 * 这一版只能问，不能动手：页面上没有任何会改东西的按钮。
 * 后台返回的文字一律进 textContent，不当成网页内容。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.chat) return;
  var el = X.el;

  var POLL_MS = 1500;
  var S = { root: null, top: null, log: null, foot: null, box: null, go: null, meter: null,
    enabled: null, projects: [], sel: null, chats: [], chat: null, limits: {}, modelReady: true,
    note: "", sig: "", seq: 0, timer: 0, opened: {} };

  (function loadStyle() {
    document.head.appendChild(el("link", { rel: "stylesheet", href: "/x/chat.css" }));
  })();

  function busy() { return !!(S.chat && S.chat.state === "busy"); }

  function money(n) {
    n = Number(n) || 0;
    return n ? n.toFixed(n < 0.1 ? 3 : 2) : "0";
  }

  // ---------- 取数 ----------
  function load() {
    var seq = ++S.seq;
    return X.api("/api/x/chat/list").then(function (r) {
      if (seq !== S.seq) return;
      if (!r || r.enabled === false) { S.enabled = false; return draw(); }
      S.enabled = true;
      if (!r.ok) { S.note = r.msg || "读不到对话"; return draw(); }
      S.projects = r.projects || [];
      S.chats = r.chats || [];
      S.limits = r.limits || {};
      S.modelReady = r.model_ready !== false;
      if (S.sel === null) {                       // 第一次进来：跟着顶栏选的项目
        var top = typeof X.project === "function" ? X.project() : "";
        S.sel = S.projects.indexOf(top) >= 0 ? top : "";
      } else if (S.sel && S.projects.indexOf(S.sel) < 0) {
        S.sel = "";
      }
      draw();
    });
  }

  function refresh() {
    if (!S.chat) return Promise.resolve();
    var id = S.chat.id;
    return X.api("/api/x/chat/get?id=" + encodeURIComponent(id)).then(function (r) {
      if (!S.chat || S.chat.id !== id) return;
      if (r && r.enabled === false) { S.enabled = false; return draw(); }
      if (r && r.ok && r.chat) { S.chat = r.chat; S.limits = r.chat.limits || S.limits; }
      else if (r && r.msg) { S.note = r.msg; S.chat.state = "idle"; }
      draw();
    });
  }

  function poll() {
    clearTimeout(S.timer);
    if (!busy() || !S.root || !S.root.isConnected) return;
    S.timer = setTimeout(function () {
      refresh().then(function () { if (busy()) poll(); else load(); });
    }, POLL_MS);
  }

  function send() {
    var text = S.box ? S.box.value.trim() : "";
    if (!text || busy()) return;
    S.go.disabled = true;
    X.api("/api/x/chat/send", { id: S.chat ? S.chat.id : "", text: text, project: S.sel || "" }).then(function (r) {
      S.note = "";
      if (r && r.enabled === false) { S.enabled = false; return draw(); }
      if (r && r.chat) S.chat = r.chat;
      if (!r || !r.ok) S.note = (r && r.msg) || "没有发出去";
      else S.box.value = "";
      draw();
      poll();
    });
  }

  function open(id) {
    S.note = "";
    if (!id) { S.chat = null; draw(); if (S.box) S.box.focus(); return; }
    X.api("/api/x/chat/get?id=" + encodeURIComponent(id)).then(function (r) {
      if (r && r.ok && r.chat) {
        S.chat = r.chat;
        if (S.projects.indexOf(r.chat.project) >= 0 || !r.chat.project) S.sel = r.chat.project || "";
      } else {
        S.note = (r && r.msg) || "打不开这次对话";
      }
      draw();
      poll();
    });
  }

  // ---------- 画 ----------
  function drawTop() {
    S.top.textContent = "";
    var sel = el("select", { cls: "select", title: "问的是哪个项目", onchange: function () { S.sel = sel.value; } },
      [el("option", { value: "", text: "不限项目" })].concat(S.projects.map(function (p) { return el("option", { value: p, text: p }); })));
    sel.value = S.sel || "";
    S.top.appendChild(sel);
    S.top.appendChild(el("button", { cls: "btn sm", type: "button", text: "新对话", onclick: function () { open(""); } }));
    var others = S.chats.filter(function (c) { return !S.chat || c.id !== S.chat.id; });
    if (others.length) {
      var past = el("select", { cls: "select x-ch-past", title: "打开以前的对话", onchange: function () { if (past.value) open(past.value); } },
        [el("option", { value: "", text: "最近的对话（" + others.length + "）" })].concat(others.map(function (c) {
          return el("option", { value: c.id, text: (c.title || "（空）") + " · " + c.turns + " 轮" });
        })));
      S.top.appendChild(past);
    }
  }

  function itemLine(item) {
    var parts = Object.keys(item).map(function (k) { return item[k]; })
      .filter(function (v) { return v !== "" && v !== null && v !== undefined; });
    return el("div", { cls: "x-ch-item", text: parts.join(" · ") });
  }

  // key 记着哪一条展开过：对话有新进展时整段重画，展开的不能跟着合上
  function drawCall(c, key) {
    var name = c.label || c.tool;
    var head = c.ok ? name + " · " + (c.count ? c.count + " 条" : "没有条目") : name + " · 没有执行：" + (c.msg || "原因不明");
    var kids = [el("summary", { cls: c.ok ? "" : "x-ch-failed", text: head })];
    (c.items || []).forEach(function (i) { kids.push(itemLine(i)); });
    if (c.note) kids.push(el("div", { cls: "x-ch-item x-ch-dim", text: c.note }));
    var box = el("details", { cls: "x-ch-call" }, kids);
    box.open = !!S.opened[key];
    box.addEventListener("toggle", function () { S.opened[key] = box.open; });
    return box;
  }

  function drawTurn(t, last) {
    var waiting = last && busy();
    var kids = [el("div", { cls: "x-ch-user", text: t.user })];
    var ans = [];
    (t.calls || []).forEach(function (c, i) { ans.push(drawCall(c, S.chat.id + "/" + t.n + "/" + i)); });
    if (t.say) ans.push(el("div", { cls: "x-ch-say" + (t.kind === "error" ? " x-ch-failed" : ""), text: t.say }));
    if (waiting) ans.push(el("div", { cls: "x-ch-dim", text: (t.calls || []).length ? "查到了一些，正在接着想…" : "正在想…" }));
    if (t.kind === "op") ans.push(el("button", { cls: "btn sm", type: "button", text: "去指令页", onclick: function () { X.show("command"); } }));
    if (t.cannot) ans.push(el("div", { cls: "x-ch-dim", text: "这件事现在在对话里做不到，已经记了一笔。" }));
    if (t.cost) ans.push(el("div", { cls: "x-ch-dim", text: "这一句花费 " + money(t.cost) }));
    kids.push(el("div", { cls: "x-ch-ans" }, ans));
    return el("div", { cls: "x-ch-turn" }, kids);
  }

  function drawLog() {
    var atEnd = S.log.scrollHeight - S.log.scrollTop - S.log.clientHeight < 40;
    S.log.textContent = "";
    if (S.note) S.log.appendChild(el("div", { cls: "x-ch-failed x-ch-note", text: S.note }));
    var turns = (S.chat && S.chat.turns) || [];
    if (!turns.length) {
      S.log.appendChild(el("div", { cls: "x-ch-dim x-ch-note", text: "问一句试试，例如：现在有什么要我处理的？有哪些任务出错了？某个设置现在是多少？" }));
      S.log.appendChild(el("div", { cls: "x-ch-dim x-ch-note", text: "现在只能问，不能让它动手：派活、处理任务、改设置还要到各自的页面去做。" }));
    }
    turns.forEach(function (t, i) { S.log.appendChild(drawTurn(t, i === turns.length - 1)); });
    if (atEnd || busy()) S.log.scrollTop = S.log.scrollHeight;
  }

  function drawFoot() {
    var c = S.chat;
    var lim = S.limits || {};
    var parts = [];
    if (c) parts.push("这次对话 " + c.turns.length + (lim.max_turns ? " / " + lim.max_turns : "") + " 轮");
    if (c) parts.push("花费 " + money(c.cost) + (lim.cost_limit ? " / 上限 " + money(lim.cost_limit) : ""));
    if (!S.modelReady) parts.push("模型还没有接上，现在发话得不到回答");
    S.meter.textContent = parts.join(" · ");
    S.go.disabled = busy();
    S.go.textContent = busy() ? "在答…" : "发送";
  }

  function draw() {
    if (!S.root) return;
    var sig = JSON.stringify([S.enabled, S.projects, S.sel, S.chats, S.chat, S.note, S.limits, S.modelReady]);
    if (sig === S.sig) return;
    S.sig = sig;
    var off = S.enabled === false;
    S.top.hidden = S.foot.hidden = off;
    if (off) {
      S.log.textContent = "";
      S.log.appendChild(el("div", { cls: "x-ch-dim x-ch-note", text: "对话没有开启。开启以后，可以在这里打字问情况：助手用只读的方式看面板上的数据，再回答你。会调用模型，会花钱。" }));
      S.log.appendChild(el("button", { cls: "btn sm", type: "button", text: "去档案页打开", onclick: function () { X.show("archive"); } }));
      return;
    }
    drawTop();
    drawLog();
    drawFoot();
  }

  function render(box) {
    if (!S.root || S.root.parentNode !== box) {
      box.textContent = "";
      S.top = el("div", { cls: "x-ch-top" });
      S.log = el("div", { cls: "x-ch-log" });
      S.box = el("textarea", { cls: "input x-ch-box", rows: "2", maxlength: "1000", spellcheck: "false", placeholder: "问点什么。回车发送，Shift + 回车换行" });
      S.box.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
      });
      S.go = el("button", { cls: "btn", type: "button", text: "发送", onclick: send });
      S.meter = el("div", { cls: "x-ch-dim x-ch-meter" });
      S.foot = el("div", { cls: "x-ch-foot" }, [el("div", { cls: "x-ch-row" }, [S.box, S.go]), S.meter]);
      S.root = el("div", { cls: "x-ch" }, [S.top, S.log, S.foot]);
      box.appendChild(S.root);
      S.sig = "";
      load().then(function () { if (S.chat) return refresh(); }).then(poll);
      return;
    }
    // 面板每次刷新数据都会走到这里：对话不跟着面板数据变，只在闲着的时候顺手更新一下清单
    if (!busy() && document.activeElement !== S.box) load();
  }

  X.chat = { open: open };
  X.view("chat", "对话", "✎", render);
})();
