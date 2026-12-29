/* 档案页：换项目、换人、换团队会变的东西都在这里看和改。
 *
 * 左边选范围（我 / 团队 / 某个项目），右边是这个范围能设的配置项。每一项写明现在的值来自哪一层，
 * 在这一层设过的可以「恢复」，回到下一层的值。
 *
 * 只用现成的配置接口：GET /api/x/conf?project=…、POST /api/x/conf。配置项的名字和说明都由接口给，
 * 这里不写任何具体的配置项，只按名字的前缀分组。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.archive) return;
  var el = X.el;

  // 按名字前缀分组；没列到的归「其他」。顺序就是显示顺序
  var GROUPS = [
    { title: "状态与分工", match: ["status", "role.", "people.", "principles", "roles"] },
    { title: "工程与资源库", match: ["engine", "layout.", "resource.", "noise.", "rules."] },
    { title: "工单", match: ["jira.", "board."] },
    { title: "构建信号", match: ["feeds."] },
    { title: "构建与标准操作", match: ["jenkins.", "commands", "ops."] },
    { title: "旁观与统计", match: ["observe.", "stats."] },
    { title: "巡检与指令", match: ["patrol.", "command.", "schedule."] },
    { title: "补消息", match: ["backfill."], panel: "backfill" },
    { title: "沟通", match: ["reply.", "estimate.", "handback."] },
    { title: "升级", match: ["ladder."] }
  ];
  var OTHER = "其他";
  var SCOPE_OF_VIEW = { me: "personal", team: "team" };     // 「我」只列个人层的项，「团队」只列团队层的项
  var LONG_TEXT = 60;                                        // 文字超过这么长就用多行框

  var S = { root: null, side: null, main: null, sel: "me", projects: [], items: [], loading: false, seq: 0, err: "", sig: "" };

  (function loadStyle() {
    var link = el("link", { rel: "stylesheet", href: "/x/archive.css" });
    document.head.appendChild(link);
  })();

  function scopeOfSel() { return SCOPE_OF_VIEW[S.sel] || "project"; }
  function projectOfSel() { return SCOPE_OF_VIEW[S.sel] ? "" : S.sel; }

  function groupOf(key) {
    for (var i = 0; i < GROUPS.length; i++) {
      for (var j = 0; j < GROUPS[i].match.length; j++) {
        var m = GROUPS[i].match[j];
        if (key === m || (m.charAt(m.length - 1) === "." && key.indexOf(m) === 0)) return GROUPS[i].title;
      }
    }
    return OTHER;
  }

  function load() {
    var seq = ++S.seq;
    S.loading = true;
    var proj = projectOfSel();
    return X.api("/api/x/conf" + (proj ? "?project=" + encodeURIComponent(proj) : "")).then(function (r) {
      if (seq !== S.seq) return;
      S.loading = false;
      if (!r || !r.ok) { S.err = (r && r.msg) || "读不到配置"; S.items = []; draw(); return; }
      var sig = JSON.stringify([proj, r.items || [], r.projects || []]);
      if (!S.err && sig === S.sig) return;         // 和画着的一样：不重画，免得打断正在看的位置
      S.sig = sig;
      S.err = "";
      S.items = r.items || [];
      S.projects = r.projects || [];
      draw();
    });
  }

  function pick(sel) {
    if (S.sel === sel) return;
    S.sel = sel;
    S.items = [];
    S.sig = "";
    draw();
    load();
  }

  // ---------- 值和输入框之间的换算 ----------
  function isPlainList(item) {
    var v = item.value;
    return item.kind === "list" && Array.isArray(v) && v.every(function (x) { return typeof x === "string"; })
      && (Array.isArray(item.default) ? item.default : []).every(function (x) { return typeof x === "string"; });
  }

  function toText(item) {
    if (item.kind === "str") return String(item.value === null || item.value === undefined ? "" : item.value);
    if (isPlainList(item)) return item.value.join("\n");
    return JSON.stringify(item.value, null, 2);
  }

  function fromText(item, text) {
    if (item.kind === "str") return { ok: true, value: text };
    if (item.kind === "int" || item.kind === "float") {
      var n = Number(text.trim());
      if (text.trim() === "" || !isFinite(n) || (item.kind === "int" && Math.floor(n) !== n)) return { ok: false, msg: item.kind === "int" ? "要填整数" : "要填数字" };
      return { ok: true, value: n };
    }
    if (isPlainList(item)) {
      return { ok: true, value: text.split("\n").map(function (l) { return l.trim(); }).filter(function (l) { return l; }) };
    }
    try { return { ok: true, value: JSON.parse(text) }; } catch (e) { return { ok: false, msg: "不是合法的 JSON：" + String(e.message || e).slice(0, 80) }; }
  }

  function save(item, value, row) {
    var body = { scope: scopeOfSel(), key: item.key, value: value };
    if (projectOfSel()) body.project = projectOfSel();
    return send(body, row);
  }

  function reset(item, row) {
    var body = { scope: scopeOfSel(), key: item.key, reset: true };
    if (projectOfSel()) body.project = projectOfSel();
    return send(body, row);
  }

  function send(body, row) {
    row.err.textContent = "";
    row.node.classList.add("x-ar-busy");
    return X.api("/api/x/conf", body).then(function (r) {
      row.node.classList.remove("x-ar-busy");
      if (!r || !r.ok) { row.err.textContent = (r && r.msg) || "没有保存"; return; }
      X.toast(r.msg || "已保存");
      load();
    });
  }

  // ---------- 画 ----------
  function control(item, row) {
    if (item.kind === "bool") {
      var box = el("input", { type: "checkbox", checked: item.value === true, onchange: function () { save(item, box.checked, row); } });
      return el("label", { cls: "x-switch" }, [box, el("span", { cls: "x-switch-track" })]);
    }
    if (item.kind === "choice") {
      var sel = el("select", { cls: "select", onchange: function () { save(item, sel.value, row); } },
        (item.choices || []).map(function (c) { return el("option", { value: c, text: String(c), selected: c === item.value }); }));
      sel.value = item.value;
      return sel;
    }
    var text = toText(item);
    var multi = item.kind === "list" || item.kind === "dict" || text.length > LONG_TEXT || text.indexOf("\n") >= 0;
    var input = multi
      ? el("textarea", { cls: "input x-ar-area", rows: Math.min(12, Math.max(2, text.split("\n").length)), spellcheck: "false" })
      : el("input", { cls: "input x-ar-line", type: "text", spellcheck: "false" });
    input.value = text;
    var btn = el("button", { cls: "x-link", type: "button", text: "保存", disabled: true, onclick: function () {
      var got = fromText(item, input.value);
      if (!got.ok) { row.err.textContent = got.msg; return; }
      save(item, got.value, row);
    } });
    input.addEventListener("input", function () { btn.disabled = input.value === text; row.err.textContent = ""; });
    return el("div", { cls: "x-ar-edit" }, [input, btn]);
  }

  function rowOf(item) {
    var row = { node: null, err: el("div", { cls: "x-set-err" }) };
    var here = item.source === scopeOfSel();
    var src = el("div", { cls: "x-set-src" }, [
      el("span", { text: "现在的值来自：" + item.source_name }),
      item.floor ? el("span", { cls: "x-ar-floor", text: "安全底线，只能更严" }) : null,
      here ? el("button", { cls: "x-link", type: "button", text: "恢复", title: "去掉这一层的设置，回到下一层的值", onclick: function () { reset(item, row); } }) : null
    ]);
    var hint = isPlainList(item) ? "一行一项" : (item.kind === "list" || item.kind === "dict") ? "按 JSON 填" : "";
    var ctl = control(item, row);
    var wide = ctl.querySelector && ctl.querySelector("textarea");      // 多行的值：输入框放到说明下面，占满一行
    row.node = el("div", { cls: "x-set-row x-ar-row" + (wide ? " x-ar-wide" : "") }, [
      el("div", { cls: "x-set-main" }, [
        el("div", { cls: "x-set-lbl", text: item.label || item.key }),
        item.help || hint ? el("div", { cls: "x-set-help", text: [item.help, hint].filter(function (s) { return s; }).join(" ") }) : null,
        src, row.err
      ]),
      el("div", { cls: "x-set-ctl x-ar-ctl" }, [ctl])
    ]);
    return row.node;
  }

  // 有的组在设置项下面还带一块自己的界面（由另一个脚本提供）。那个脚本没加载上就不放
  function panelOf(title) {
    for (var i = 0; i < GROUPS.length; i++) {
      var name = GROUPS[i].title === title ? GROUPS[i].panel : "";
      if (!name) continue;
      try {
        var mod = X[name];
        return mod && typeof mod.panel === "function" ? mod.panel() : null;
      } catch (e) { return null; }
    }
    return null;
  }

  function drawSide() {
    var list = [{ id: "me", name: "我" }, { id: "team", name: "团队" }].concat(S.projects.map(function (p) { return { id: p, name: p }; }));
    S.side.textContent = "";
    list.forEach(function (it, i) {
      if (i === 2) S.side.appendChild(el("div", { cls: "x-ar-sep", text: "项目" }));
      S.side.appendChild(el("button", { cls: "x-ar-pick" + (S.sel === it.id ? " x-on" : ""), type: "button", text: it.name, onclick: function () { pick(it.id); } }));
    });
    if (!S.projects.length) S.side.appendChild(el("div", { cls: "x-note", text: "还没有登记项目" }));
  }

  function drawMain() {
    S.main.textContent = "";
    if (S.err) { S.main.appendChild(el("div", { cls: "x-set-err", text: S.err })); return; }
    var scope = scopeOfSel();
    var mine = S.items.filter(function (i) { return i.scope === scope; });
    if (!mine.length) { S.main.appendChild(el("div", { cls: "x-note", text: S.loading ? "读取中…" : "这个范围没有可以设的项" })); return; }
    var head = scope === "project" ? "「" + S.sel + "」这个项目自己的设置。没设的沿用个人、团队的值。"
      : scope === "personal" ? "只对我生效的设置。" : "团队共用的设置，所有项目都用。";
    S.main.appendChild(el("div", { cls: "x-note", text: head }));
    GROUPS.map(function (g) { return g.title; }).concat([OTHER]).forEach(function (title) {
      var rows = mine.filter(function (i) { return groupOf(i.key) === title; });
      if (!rows.length) return;
      S.main.appendChild(el("div", { cls: "x-set-title", text: title }));
      rows.forEach(function (i) { S.main.appendChild(rowOf(i)); });
      var extra = panelOf(title);
      if (extra) S.main.appendChild(extra);
    });
  }

  function draw() {
    if (!S.root) return;
    drawSide();
    drawMain();
  }

  function editing() {
    var a = document.activeElement;
    if (a && S.main && S.main.contains(a) && (a.tagName === "TEXTAREA" || a.tagName === "INPUT" || a.tagName === "SELECT")) return true;
    return !!(S.main && S.main.querySelector(".x-ar-edit button:enabled"));      // 改了还没点保存的也算
  }

  function render(box) {
    if (!S.root || S.root.parentNode !== box) {
      box.textContent = "";
      S.side = el("div", { cls: "x-ar-side" });
      S.main = el("div", { cls: "x-ar-main" });
      S.root = el("div", { cls: "x-ar" }, [S.side, S.main]);
      box.appendChild(S.root);
      draw();
      load();
      return;
    }
    if (!editing() && !S.loading) load();        // 正在填的时候不重画，免得把没保存的字冲掉
  }

  X.archive = { groupOf: groupOf, fromText: fromText, toText: toText };
  X.view("archive", "档案", "▤", render);
})();
