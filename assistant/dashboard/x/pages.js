/* 生成的页面：对话里扫描以后保留下来的页面，每个在左侧是一个标签。这一版只能看。
 *
 * 只用页面自己的接口（/api/x/pages/…）。页面上画什么由后台存的声明决定：块的种类、列的种类是固定的几种，
 * 这里只认这几种，别的不画。对象的状态每次打开页面时取一次，后台不轮询。
 * 所有文字进 textContent。链接只经 CSMX.extlink 建：地址必须在后台给出的来源地址之下，否则只显示文字。
 * 这里的按钮只改页面自己（所属项目、隐藏、删除）和重新去读来源，没有任何会触发构建的东西。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.pages) return;
  var el = X.el;

  var STATE = { success: "成功", failure: "失败", unstable: "不稳定", aborted: "已中止", running: "进行中", never: "还没有构建过" };
  var COLS = { name: "名字", state: "状态", when: "时间", link: "链接", path: "位置" };
  var known = {};          // 页面编号 -> 已经登记了视图
  var P = {};              // 页面编号 -> 这个页面现在的数据和界面

  (function loadStyle() {
    document.head.appendChild(el("link", { rel: "stylesheet", href: "/x/pages.css" }));
  })();

  function post(path, body) { return X.api("/api/x/pages/" + path, body); }

  // ---------- 标签：和后台的页面清单对齐 ----------
  function reload() {
    return X.api("/api/x/pages/list").then(function (r) {
      var have = {};
      ((r && r.ok && r.pages) || []).forEach(function (p) {
        have[p.id] = 1;
        if (known[p.id]) return;
        known[p.id] = 1;
        X.view("pg-" + p.id, p.title, p.icon || "▤", function (box) { render(p.id, box); });
      });
      Object.keys(known).forEach(function (id) {
        if (have[id]) return;
        X.unview("pg-" + id);
        delete known[id];
        delete P[id];
      });
    });
  }

  // ---------- 取数 ----------
  function load(id) {
    var S = P[id];
    return X.api("/api/x/pages/get?id=" + encodeURIComponent(id)).then(function (r) {
      if (!r || !r.ok) { S.err = (r && r.msg) || "页面读不到"; S.decl = null; return draw(id); }
      take(S, r);
      draw(id);
      return fetchState(id, false);
    });
  }

  function take(S, r) {
    S.err = "";
    S.decl = r.page;
    S.origin = r.origin || "";
    S.projects = r.projects || [];
    S.connect = r.connect !== false;
  }

  function fetchState(id, force) {
    var S = P[id];
    if (!S || !S.decl) return Promise.resolve();
    if (!S.connect) { S.stateNote = "扫描没有开启，取不到状态。清单是上次扫描时的。"; return Promise.resolve(draw(id)); }
    S.loading = true;
    draw(id);
    return post("state", { id: id, force: !!force }).then(function (r) {
      S.loading = false;
      if (r && r.ok) { S.states = r.states || {}; S.ts = r.ts || 0; S.stateNote = ""; }
      else S.stateNote = (r && r.msg) || "状态取不到";
      draw(id);
    });
  }

  function change(id, body, okMsg) {
    var S = P[id];
    return post("object", Object.assign({ id: id }, body)).then(function (r) {
      if (!r || !r.ok) { X.toast((r && r.msg) || "没有成功", "err"); return; }
      take(S, r);
      if (okMsg) X.toast(okMsg);
      draw(id);
    });
  }

  function rescan(id) {
    var S = P[id];
    S.loading = true;
    draw(id);
    post("rescan", { id: id }).then(function (r) {
      S.loading = false;
      if (!r || !r.ok) { S.note = "没有扫成：" + ((r && r.msg) || "原因不明"); return draw(id); }
      take(S, r);
      S.note = "重新扫描：" + (r.msg || "做完了");
      fetchState(id, true);
    });
  }

  function remove(id) {
    post("delete", { id: id }).then(function (r) {
      if (!r || !r.ok) { X.toast((r && r.msg) || "没有删掉", "err"); return; }
      X.toast("页面已删除");
      reload();
    });
  }

  // ---------- 画 ----------
  function clock(ts) {
    if (!ts) return "";
    var d = new Date(ts * 1000);
    var two = function (n) { return (n < 10 ? "0" : "") + n; };
    return two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds());
  }

  function visible(S) {
    var top = typeof X.project === "function" ? X.project() : "";
    return (S.decl.objects || []).filter(function (o) { return !o.hidden && (!top || (o.project || "") === top); });
  }

  function stateOf(S, o) {
    if (o.gone) return { text: "来源里已经没有", cls: "x-pg-dim" };
    var s = (S.states || {})[o.id];
    if (!s) return { text: S.loading ? "正在取…" : "", cls: "x-pg-dim" };
    if (s.error) return { text: s.error, cls: "x-pg-dim" };
    var label = STATE[s.result] || s.result || "";
    return { text: label + (s.number ? " #" + s.number : ""), cls: "x-pg-s-" + (STATE[s.result] ? s.result : "other"), when: s.when || "", url: s.url || "" };
  }

  function drawHead(id, S) {
    var d = S.decl;
    var btn = function (text, fn, cls) { return el("button", { cls: cls || "btn sm", type: "button", text: text, disabled: !!S.loading, onclick: fn }); };
    var del = btn("删除", function () {
      if (S.sure) return remove(id);
      S.sure = true;
      draw(id);
      setTimeout(function () { S.sure = false; draw(id); }, 4000);
    }, "btn sm ghost");
    if (S.sure) del.textContent = "再点一次确认删除";
    var kids = [
      el("span", { cls: "x-pg-title", text: d.title }),
      el("span", { cls: "x-pg-dim", text: S.loading ? "正在取…" : (S.ts ? "上次刷新 " + clock(S.ts) : "") }),
      btn("刷新", function () { fetchState(id, true); }),
      btn("重新扫描", function () { rescan(id); }, "btn sm ghost")
    ];
    if (d.chat && X.chat && typeof X.chat.open === "function") {
      kids.push(btn("继续修改", function () { X.show("chat"); X.chat.open(d.chat); }, "btn sm ghost"));
    }
    kids.push(btn("提意见", function () { S.fb = !S.fb; draw(id); }, "btn sm ghost"));
    kids.push(del);
    return el("div", { cls: "x-pg-head" }, kids);
  }

  function drawFeedback(id, S) {
    var box = el("input", { cls: "input x-pg-fb", type: "text", maxlength: "500", placeholder: "这个页面哪里不合适、还想看什么", spellcheck: "false" });
    var send = function () {
      var text = box.value.trim();
      if (!text) return;
      X.api("/api/x/feedback", { where: "页面：" + S.decl.title, text: text }).then(function (r) {
        X.toast(r && r.ok ? "记下了" : ((r && r.msg) || "没有记上"), r && r.ok ? "" : "err");
        if (r && r.ok) { S.fb = false; draw(id); }
      });
    };
    box.addEventListener("keydown", function (e) { if (e.key === "Enter" && !e.isComposing) send(); });
    return el("div", { cls: "x-pg-row" }, [box, el("button", { cls: "btn sm", type: "button", text: "记下", onclick: send })]);
  }

  function drawSummary(S) {
    var objs = visible(S);
    var n = {};
    objs.forEach(function (o) { var t = stateOf(S, o).text.replace(/ #\d+$/, "") || "还不知道"; n[t] = (n[t] || 0) + 1; });
    var kids = [el("div", { cls: "x-pg-num" }, [el("b", { text: String(objs.length) }), el("span", { text: "个对象" })])];
    Object.keys(n).sort(function (a, b) { return n[b] - n[a]; }).slice(0, 6).forEach(function (k) {
      kids.push(el("div", { cls: "x-pg-num" }, [el("b", { text: String(n[k]) }), el("span", { text: k })]));
    });
    return el("div", { cls: "x-pg-sum" }, kids);
  }

  function cell(S, o, col) {
    var st = stateOf(S, o);
    if (col === "name") {
      return el("span", { cls: "x-pg-name" }, [o.name, o["new"] ? el("span", { cls: "x-pg-tag", text: "新" }) : null]);
    }
    if (col === "state") return el("span", { cls: st.cls, text: st.text });
    if (col === "when") return el("span", { cls: "x-pg-dim", text: st.when || "" });
    if (col === "path") return el("span", { cls: "x-pg-dim", text: o.path || "顶层" });
    if (col === "link") {
      var a = X.extlink("打开", o.url, S.origin);
      a.className = "x-pg-link";
      return a;
    }
    return null;
  }

  function drawRow(id, S, o, cols) {
    var sel = el("select", { cls: "select x-pg-proj", title: "这个对象属于哪个项目", onchange: function () { change(id, { object: o.id, project: sel.value }); } },
      [el("option", { value: "", text: "全局" })].concat((S.projects || []).map(function (p) { return el("option", { value: p, text: p }); })));
    sel.value = o.project || "";
    var tail = [sel];
    if (o.gone) tail.push(el("button", { cls: "x-link", type: "button", text: "删掉", onclick: function () { change(id, { object: o.id, remove: true }, "已从页面里删掉"); } }));
    else tail.push(el("button", { cls: "x-link", type: "button", text: "隐藏", onclick: function () { change(id, { object: o.id, hidden: true }); } }));
    return el("div", { cls: "x-pg-line" + (o.gone ? " x-pg-gone" : "") }, cols.map(function (c) {
      return el("div", { cls: "x-pg-c x-pg-c-" + c }, [cell(S, o, c)]);
    }).concat([el("div", { cls: "x-pg-c x-pg-c-tail" }, tail)]));
  }

  function drawObjects(id, S, block) {
    var cols = (block.columns || []).filter(function (c) { return COLS[c]; });
    var objs = visible(S);
    var out = [el("div", { cls: "x-pg-line x-pg-th" }, cols.map(function (c) { return el("div", { cls: "x-pg-c x-pg-c-" + c, text: COLS[c] }); })
      .concat([el("div", { cls: "x-pg-c x-pg-c-tail", text: "所属项目" })]))];
    if (!objs.length) out.push(el("div", { cls: "x-pg-dim x-pg-empty", text: "这里没有对象。" + (X.project && X.project() ? "顶栏选了项目，只显示这个项目的。" : "") }));
    if (block.group_by === "none") {
      objs.forEach(function (o) { out.push(drawRow(id, S, o, cols)); });
    } else {
      var groups = {};
      objs.forEach(function (o) { (groups[o.project || ""] = groups[o.project || ""] || []).push(o); });
      Object.keys(groups).sort(function (a, b) { return a === "" ? 1 : b === "" ? -1 : a < b ? -1 : 1; }).forEach(function (g) {     // 全局排最后
        out.push(el("div", { cls: "x-pg-group", text: (g || "全局") + "　" + groups[g].length + " 个" }));
        groups[g].forEach(function (o) { out.push(drawRow(id, S, o, cols)); });
      });
    }
    return el("div", { cls: "x-pg-table" }, out);
  }

  function drawHidden(id, S) {
    var hid = (S.decl.objects || []).filter(function (o) { return o.hidden; });
    if (!hid.length) return null;
    return el("details", { cls: "x-pg-hidden" }, [el("summary", { text: "已隐藏 " + hid.length + " 个" })].concat(hid.map(function (o) {
      return el("div", { cls: "x-pg-line" }, [el("div", { cls: "x-pg-c x-pg-c-name", text: o.name }),
        el("div", { cls: "x-pg-c x-pg-c-tail" }, [el("button", { cls: "x-link", type: "button", text: "显示", onclick: function () { change(id, { object: o.id, hidden: false }); } })])]);
    })));
  }

  function draw(id) {
    var S = P[id];
    if (!S || !S.root) return;
    S.root.textContent = "";
    if (!S.decl) { S.root.appendChild(el("div", { cls: "x-pg-dim", text: S.err || "正在读取…" })); return; }
    S.proj = typeof X.project === "function" ? X.project() : "";
    S.root.appendChild(drawHead(id, S));
    if (S.fb) S.root.appendChild(drawFeedback(id, S));
    if (S.note) S.root.appendChild(el("div", { cls: "x-pg-dim", text: S.note }));
    if (S.stateNote) S.root.appendChild(el("div", { cls: "x-pg-warn", text: S.stateNote }));
    (S.decl.blocks || []).forEach(function (b) {
      if (b.type === "summary") S.root.appendChild(drawSummary(S));
      else if (b.type === "objects") S.root.appendChild(drawObjects(id, S, b));
      else if (b.type === "note") S.root.appendChild(el("div", { cls: "x-pg-notetext", text: b.text || "" }));
      else if (b.type === "links") {
        S.root.appendChild(el("div", { cls: "x-pg-links" }, (b.items || []).map(function (it) { return X.extlink(it.text, it.url, S.origin); })));
      }
    });
    var hid = drawHidden(id, S);
    if (hid) S.root.appendChild(hid);
  }

  function render(id, box) {
    var S = P[id] = P[id] || {};
    if (!S.root || S.root.parentNode !== box) {
      box.textContent = "";
      S.root = el("div", { cls: "x-pg" });
      box.appendChild(S.root);
      draw(id);
      load(id);
      return;
    }
    // 面板每次刷新数据都会走到这里。状态不跟着面板轮询：只有顶栏换了项目才重画
    var top = typeof X.project === "function" ? X.project() : "";
    if (S.decl && top !== S.proj) draw(id);
  }

  X.pages = { reload: reload };
  reload();
})();
