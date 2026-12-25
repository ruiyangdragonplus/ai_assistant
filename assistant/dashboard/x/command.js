/* 指令页：说一句话，对到一个标准操作，看预览，确认后执行。
 *
 * 只用指令自己的接口（/api/x/command/…）。页面不写任何具体的操作、项目和构建任务：都由接口给。
 * 对外的动作只在点了确认以后由后台去做。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.command) return;
  var el = X.el;

  var STATE = { preview: "预览，还没有执行", running: "正在执行…", waiting: "在等结果…", waiting_confirm: "等你确认",
    failed: "停在失败的一步", done: "做完了", cancelled: "已终止" };
  var STEP = { pending: "还没做", running: "正在做", waiting: "在等结果", ok: "✓ 做完", failed: "✗ 失败", skipped: "跳过了" };
  var LIVE = { running: 1, waiting: 1 };
  var POLL_MS = 3000;

  var S = { root: null, top: null, main: null, enabled: null, projects: [], sel: "", ops: [], runs: [], run: null,
    ask: null, note: "", text: "", sig: "", seq: 0, timer: 0 };

  (function loadStyle() {
    document.head.appendChild(el("link", { rel: "stylesheet", href: "/x/command.css" }));
  })();

  function editing() {
    var a = document.activeElement;
    return !!(a && S.root && S.root.contains(a) && (a.tagName === "INPUT" || a.tagName === "SELECT" || a.tagName === "TEXTAREA"));
  }

  function load() {
    var seq = ++S.seq;
    return X.api("/api/x/command/runs" + (S.sel ? "?project=" + encodeURIComponent(S.sel) : "")).then(function (r) {
      if (seq !== S.seq) return;
      if (!r || r.enabled === false) { S.enabled = false; return draw(); }
      S.enabled = true;
      if (!r.ok) { S.note = r.msg || "读不到运行记录"; return draw(); }
      S.projects = r.projects || [];
      if (S.projects.indexOf(S.sel) < 0) S.sel = S.projects[0] || "";
      S.ops = r.ops || [];
      S.runs = r.runs || [];
      if (S.run) {
        var fresh = S.runs.filter(function (x) { return x.id === S.run.id; })[0];
        if (fresh) S.run = fresh;
      }
      draw();
    });
  }

  function poll() {
    clearTimeout(S.timer);
    if (S.run && LIVE[S.run.status] && S.root && S.root.isConnected) S.timer = setTimeout(function () { load().then(poll); }, POLL_MS);
  }

  function say(text, params) {
    if (!text.trim()) return;
    S.text = text;
    X.api("/api/x/command/handle", { text: text, project: S.sel, params: params || null }).then(function (r) {
      S.ask = null; S.note = "";
      if (!r || !r.ok) { S.note = (r && r.msg) || "没有成功"; }
      else if (r.kind === "ask") { S.ask = r; S.note = r.msg || ""; }
      else if (r.kind === "adhoc") { S.run = null; S.note = r.msg || ""; }
      else { S.run = r.run; }
      S.sig = "";
      load().then(poll);
    });
  }

  function act(path, okMsg) {
    return X.api("/api/x/command/" + path, { id: S.run.id }).then(function (r) {
      if (!r || !r.ok) X.toast((r && r.msg) || "没有成功", "err");
      else if (okMsg) X.toast(okMsg);
      if (r && r.run) S.run = r.run;
      S.sig = "";
      load().then(poll);
    });
  }

  // ---------- 画 ----------
  function drawTop() {
    S.top.textContent = "";
    var sel = el("select", { cls: "select", onchange: function () { S.sel = sel.value; S.run = null; S.ask = null; S.note = ""; S.sig = ""; load(); } },
      S.projects.map(function (p) { return el("option", { value: p, text: p }); }));
    sel.value = S.sel;
    var box = el("input", { cls: "input x-cm-box", type: "text", placeholder: "说一句要做什么，例如某个标准操作的名字", spellcheck: "false" });
    box.value = S.text;
    box.addEventListener("keydown", function (e) { if (e.key === "Enter") say(box.value); });
    var go = el("button", { cls: "btn sm", type: "button", text: "看预览", onclick: function () { say(box.value); } });
    S.top.appendChild(sel);
    S.top.appendChild(box);
    S.top.appendChild(go);
  }

  function drawAsk() {
    var a = S.ask;
    var picks = {};
    var rows = (a.missing || []).map(function (m) {
      var ctl;
      if (m.choices && m.choices.length) {
        ctl = el("select", { cls: "select" }, m.choices.map(function (c) { return el("option", { value: c, text: c }); }));
      } else if (m.choices) {
        ctl = el("span", { cls: "x-note", text: "档案里还没有登记" });
      } else {
        ctl = el("input", { cls: "input", type: "text", spellcheck: "false" });
      }
      picks[m.name] = ctl;
      return el("div", { cls: "x-cm-askrow" }, [el("span", { cls: "x-set-lbl", text: m.label }), ctl]);
    });
    var ok = el("button", { cls: "btn sm", type: "button", text: "看预览", onclick: function () {
      var params = {};
      Object.keys(picks).forEach(function (k) { if (picks[k].value !== undefined) params[k] = picks[k].value; });
      say(S.text, params);
    } });
    var blocked = (a.missing || []).some(function (m) { return m.choices && !m.choices.length; });
    return el("div", { cls: "x-cm-card" }, [el("div", { cls: "x-cm-title", text: "「" + a.op + "」还差几项" })].concat(rows)
      .concat([blocked ? el("button", { cls: "btn sm", type: "button", text: "去档案页", onclick: function () { X.show("archive"); } }) : ok]));
  }

  // 画一条运行记录：步骤、状态、哪一步要确认和原因、几个按钮。别的页面也用它（生成的页面上的触发）。
  // 按钮点了调 onAct(动作)：confirm 确认、retry 重做这一步、skip 跳过这一步、cancel 终止。
  function card(run, onAct) {
    var head = el("div", { cls: "x-cm-title" }, [
      el("span", { text: run.op || "计划：" + (run.ops || []).join(" → ") }),
      el("span", { cls: "x-cm-state x-cm-" + run.status, text: STATE[run.status] || run.status })
    ]);
    var steps = (run.steps || []).map(function (s, i) {
      var here = i === run.cursor && (run.status === "failed" || run.status === "waiting_confirm" || run.status === "waiting");
      return el("div", { cls: "x-cm-step" + (here ? " x-cm-here" : "") }, [
        el("span", { cls: "x-cm-no", text: String(i + 1) }),
        el("div", { cls: "x-cm-stepmain" }, [
          el("div", { text: s.label || s.run }),
          s.must_confirm ? el("div", { cls: "x-cm-gate", text: "要确认：" + s.must_confirm }) : null,
          s.msg ? el("div", { cls: s.status === "failed" ? "x-set-err" : "x-note", text: s.msg }) : null
        ]),
        el("span", { cls: "x-cm-st x-cm-st-" + s.status, text: STEP[s.status] || s.status })
      ]);
    });
    var btns = [];
    var b = function (text, fn, cls) { btns.push(el("button", { cls: cls || "btn sm", type: "button", text: text, onclick: fn })); };
    if (run.status === "preview") b("确认并执行", function () { onAct("confirm"); }, "btn");
    if (run.status === "waiting_confirm") b("确认这一步", function () { onAct("confirm"); }, "btn");
    if (run.status === "failed") b("重做这一步", function () { onAct("retry"); });
    if (run.status === "failed" || run.status === "waiting_confirm") b("跳过这一步", function () { onAct("skip"); });
    if (run.status !== "done" && run.status !== "cancelled") b("终止", function () { onAct("cancel"); }, "btn sm ghost");
    return el("div", { cls: "x-cm-card" }, [head, run.text ? el("div", { cls: "x-note", text: (run.src === "button" ? "来自：" : "原话：") + run.text }) : null]
      .concat(steps).concat([el("div", { cls: "x-cm-btns" }, btns)]));
  }

  function drawRun(run) {
    return card(run, function (a) { act(a, a === "cancel" ? "已终止" : ""); });
  }

  function drawMain() {
    S.main.textContent = "";
    if (S.note) S.main.appendChild(el("div", { cls: "x-note x-cm-note", text: S.note }));
    if (S.ask) S.main.appendChild(drawAsk());
    if (S.run) S.main.appendChild(drawRun(S.run));

    var others = S.runs.filter(function (r) { return !S.run || r.id !== S.run.id; }).slice(0, 8);
    if (others.length) {
      S.main.appendChild(el("div", { cls: "x-set-title", text: "最近的运行" }));
      others.forEach(function (r) {
        S.main.appendChild(el("button", { cls: "x-cm-line", type: "button", onclick: function () { S.run = r; S.ask = null; S.note = ""; S.sig = ""; draw(); poll(); } }, [
          el("span", { text: r.op || (r.ops || []).join(" → ") }),
          el("span", { cls: "x-note", text: r.text || "" }),
          el("span", { cls: "x-cm-state x-cm-" + r.status, text: STATE[r.status] || r.status })
        ]));
      });
    }
    S.main.appendChild(el("div", { cls: "x-set-title", text: "这个项目能用的标准操作" }));
    if (!S.ops.length) S.main.appendChild(el("div", { cls: "x-note", text: "还没有。" }));
    S.ops.forEach(function (o) {
      S.main.appendChild(el("div", { cls: "x-cm-op" }, [
        el("div", {}, [el("span", { cls: "x-set-lbl", text: o.name }), el("span", { cls: "x-note", text: "　" + (o.aliases || []).join("、") })]),
        el("div", { cls: "x-set-help", text: [o.summary, o.level_name, "步骤：" + (o.steps || []).join(" → ")].filter(function (s) { return s; }).join(" · ") })
      ]));
    });
  }

  function draw() {
    if (!S.root) return;
    var sig = JSON.stringify([S.enabled, S.projects, S.sel, S.ops, S.runs, S.run, S.ask, S.note]);
    if (sig === S.sig) return;
    S.sig = sig;
    if (S.enabled === false) {
      S.top.textContent = "";
      S.main.textContent = "";
      S.main.appendChild(el("div", { cls: "x-note", text: "指令没有开启。开启以后，可以用一句话执行标准操作：先出预览，由你确认后再执行。" }));
      S.main.appendChild(el("button", { cls: "btn sm", type: "button", text: "去档案页打开", onclick: function () { X.show("archive"); } }));
      return;
    }
    if (!editing() || !S.top.firstChild) drawTop();
    drawMain();
  }

  function render(box) {
    if (!S.root || S.root.parentNode !== box) {
      box.textContent = "";
      S.top = el("div", { cls: "x-cm-top" });
      S.main = el("div", { cls: "x-cm-body" });
      S.root = el("div", { cls: "x-cm" }, [S.top, S.main]);
      box.appendChild(S.root);
      S.sig = "";
      load().then(poll);
      return;
    }
    if (!editing()) load().then(poll);
  }

  X.command = { say: say, card: card, live: LIVE };
  X.view("command", "指令", "›", render);
})();
