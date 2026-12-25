/* 巡检页：选一个项目开始巡检，看分发表，改建议，确认后执行。
 *
 * 只用巡检自己的接口（/api/x/patrol/…）。页面不写任何具体的项目、人名和状态名：项目清单、建议的叫法都由接口给。
 * 写共享系统的动作只在点了「确认并执行」以后由后台去做，这个页面本身不做。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.patrol) return;
  var el = X.el;

  var ORDER = ["handoff", "mine_auto", "blocked", "mine_manual", "unjudged", "skip"];      // 分组的显示顺序
  var BUSY = { pulling: "正在拉工单…", judging: "正在评估…", running: "正在执行…" };
  var POLL_MS = 2000;

  var S = { root: null, head: null, main: null, enabled: null, projects: [], sel: "", patrol: null, msg: "", sig: "", seq: 0, timer: 0 };

  (function loadStyle() {
    document.head.appendChild(el("link", { rel: "stylesheet", href: "/x/patrol.css" }));
  })();

  function busy() { return !!(S.patrol && BUSY[S.patrol.status]); }

  function editing() {
    var a = document.activeElement;
    return !!(a && S.main && S.main.contains(a) && (a.tagName === "INPUT" || a.tagName === "SELECT"));
  }

  function load() {
    var seq = ++S.seq;
    return X.api("/api/x/patrol/list").then(function (r) {
      if (seq !== S.seq) return;
      if (!r || r.enabled === false) { S.enabled = false; S.msg = (r && r.msg) || ""; S.patrol = null; return draw(); }
      if (!r.ok) { S.enabled = true; S.msg = r.msg || "读不到巡检记录"; return draw(); }
      S.enabled = true;
      S.projects = r.projects || [];
      if (S.projects.indexOf(S.sel) < 0) S.sel = S.projects[0] || "";
      if (!S.sel) { S.patrol = null; S.msg = ""; return draw(); }
      return X.api("/api/x/patrol/get?project=" + encodeURIComponent(S.sel)).then(function (g) {
        if (seq !== S.seq) return;
        S.patrol = g && g.ok ? g.patrol : null;
        S.msg = "";
        draw();
      });
    });
  }

  function poll() {
    clearTimeout(S.timer);
    if (busy() && S.root && S.root.isConnected) S.timer = setTimeout(function () { load().then(poll); }, POLL_MS);
  }

  function post(path, body, okMsg) {
    return X.api(path, body).then(function (r) {
      if (!r || !r.ok) X.toast((r && r.msg) || "没有成功", "err");
      else if (okMsg !== false) X.toast(okMsg || r.msg || "好了");
      S.sig = "";
      return load().then(poll).then(function () { return r; });
    });
  }

  // ---------- 画 ----------
  function drawHead() {
    S.head.textContent = "";
    if (!S.projects.length) {
      S.head.appendChild(el("div", { cls: "x-note", text: "还没有项目填了「巡检用的工单查询条件」。到档案页选一个项目填上，这里就能选它。" }));
      S.head.appendChild(el("button", { cls: "btn sm", type: "button", text: "去档案页", onclick: function () { X.show("archive"); } }));
      return;
    }
    var sel = el("select", { cls: "select", onchange: function () { S.sel = sel.value; S.patrol = null; S.sig = ""; draw(); load().then(poll); } },
      S.projects.map(function (p) { return el("option", { value: p, text: p }); }));
    sel.value = S.sel;
    var go = el("button", { cls: "btn sm", type: "button", text: "开始巡检", disabled: busy(), onclick: function () {
      go.disabled = true;
      post("/api/x/patrol/start", { project: S.sel }, "开始巡检");
    } });
    S.head.appendChild(sel);
    S.head.appendChild(go);
  }

  function ticketRow(p, t, people) {
    var canEdit = p.status === "ready";
    var left = el("div", { cls: "x-pt-main" }, [
      el("div", { cls: "x-pt-title" }, [el("span", { cls: "x-pt-key", text: t.key }), el("span", { text: t.title || "" })]),
      el("div", { cls: "x-pt-meta", text: [t.status, t.assignee ? "经办 " + t.assignee : "没有经办人", t.priority, t.size ? "大小 " + t.size.toUpperCase() : ""]
        .filter(function (s) { return s; }).join(" · ") }),
      t.why ? el("div", { cls: "x-pt-why", text: (t.by === "rule" ? "规则：" : t.by === "user" ? "我改的：" : "") + t.why }) : null,
      t.result ? el("div", { cls: t.result.ok ? "x-pt-ok" : "x-set-err", text: (t.result.ok ? "✓ " : "✗ ") + (t.result.msg || (t.result.ok ? "做完了" : "没有做成")) }) : null
    ]);
    var ctl = el("div", { cls: "x-pt-ctl" });
    if (canEdit) {
      var to = null;
      var send = function () {
        post("/api/x/patrol/edit", { id: p.id, key: t.key, verdict: pick.value, to: to ? to.value.trim() : "", why: "" }, false);
      };
      var pick = el("select", { cls: "select", onchange: send }, ORDER.filter(function (v) { return v !== "unjudged" || t.verdict === "unjudged"; })
        .map(function (v) { return el("option", { value: v, text: (p.names && p.names[v]) || v, disabled: v === "unjudged" }); }));
      pick.value = t.verdict;
      ctl.appendChild(pick);
      if (t.verdict === "handoff") {
        to = el("input", { cls: "input", type: "text", placeholder: "转给谁", spellcheck: "false", onchange: send });
        to.value = t.to || "";
        if (people.length) {
          var listId = "x-pt-people";
          to.setAttribute("list", listId);
        }
        ctl.appendChild(to);
      }
      ctl.appendChild(el("button", { cls: "x-link", type: "button", text: "重评", onclick: function () {
        post("/api/x/patrol/rejudge", { id: p.id, key: t.key }, false);
      } }));
    } else if (t.verdict === "handoff" && t.to) {
      ctl.appendChild(el("span", { cls: "x-pt-meta", text: "转给 " + t.to }));
    }
    return el("div", { cls: "x-pt-row" }, [left, ctl]);
  }

  function drawMain() {
    S.main.textContent = "";
    if (S.msg) S.main.appendChild(el("div", { cls: "x-set-err", text: S.msg }));
    var p = S.patrol;
    if (!p) {
      if (S.sel) S.main.appendChild(el("div", { cls: "x-note", text: "这个项目还没有巡检过。点「开始巡检」把看板上的工单拉下来过一遍。" }));
      return;
    }
    var when = new Date((p.created_ts || 0) * 1000);
    var line = ["共 " + p.total + " 张", "评估花费 $" + Number(p.cost || 0).toFixed(2),
      when.getFullYear() > 2000 ? "开始于 " + when.toLocaleString() : ""].filter(function (s) { return s; }).join(" · ");
    S.main.appendChild(el("div", { cls: "x-pt-sum" }, [
      el("span", { cls: "x-pt-state", text: BUSY[p.status] || (p.status === "ready" ? "等你确认" : p.status === "done" ? "已执行" : "没有做完") }),
      el("span", { cls: "x-note", text: line })
    ]));
    if (p.error) S.main.appendChild(el("div", { cls: "x-set-err", text: "出错了：" + p.error }));
    if (p.warn) S.main.appendChild(el("div", { cls: "x-pt-warn", text: p.warn }));
    if (p.truncated) S.main.appendChild(el("div", { cls: "x-pt-warn", text: "工单比一次能拉的上限多，这次没有拉全。" }));

    var people = [];
    (p.tickets || []).forEach(function (t) { if (t.to && people.indexOf(t.to) < 0) people.push(t.to); });
    if (people.length) {
      S.main.appendChild(el("datalist", { id: "x-pt-people" }, people.map(function (n) { return el("option", { value: n }); })));
    }
    ORDER.forEach(function (v) {
      var rows = (p.tickets || []).filter(function (t) { return t.verdict === v; });
      if (!rows.length) return;
      var acts = (p.actionable || []).indexOf(v) >= 0;
      S.main.appendChild(el("div", { cls: "x-set-title", text: ((p.names && p.names[v]) || v) + " " + rows.length + (acts ? "" : "（确认后不会动这些）") }));
      rows.forEach(function (t) { S.main.appendChild(ticketRow(p, t, people)); });
    });

    var todo = (p.tickets || []).filter(function (t) { return (p.actionable || []).indexOf(t.verdict) >= 0 && !(t.result && t.result.ok); });
    if ((p.status === "ready" || p.status === "done") && todo.length) {
      var go = el("button", { cls: "btn", type: "button", text: (p.status === "done" ? "把没做成的再做一遍（" : "确认并执行（") + todo.length + " 张）", onclick: function () {
        if (!window.confirm("确认以后助手会按这张表去改派、评论、排队，一共 " + todo.length + " 张。继续吗？")) return;
        go.disabled = true;
        post("/api/x/patrol/confirm", { id: p.id }, false);
      } });
      S.main.appendChild(el("div", { cls: "x-pt-foot" }, [go,
        el("span", { cls: "x-note", text: "只执行「转给别人」「助手可以直接做」「卡住」这三类；其余的只是给你看。" })]));
    }
  }

  function draw() {
    if (!S.root) return;
    var sig = JSON.stringify([S.enabled, S.projects, S.sel, S.patrol, S.msg]);
    if (sig === S.sig) return;
    S.sig = sig;
    if (S.enabled === false) {
      S.head.textContent = "";
      S.main.textContent = "";
      S.main.appendChild(el("div", { cls: "x-note", text: "巡检没有开启。开启以后，可以把一个项目看板上的工单全拉下来，逐张给出归谁的建议，由你确认后再执行。" }));
      S.main.appendChild(el("button", { cls: "btn sm", type: "button", text: "去档案页打开", onclick: function () { X.show("archive"); } }));
      return;
    }
    drawHead();
    drawMain();
  }

  function render(box) {
    if (!S.root || S.root.parentNode !== box) {
      box.textContent = "";
      S.head = el("div", { cls: "x-pt-head" });
      S.main = el("div", { cls: "x-pt-body" });
      S.root = el("div", { cls: "x-pt" }, [S.head, S.main]);
      box.appendChild(S.root);
      S.sig = "";
      load().then(poll);
      return;
    }
    if (!editing()) load().then(poll);        // 正在填的时候不重画
  }

  X.patrol = { order: ORDER };
  X.view("patrol", "巡检", "⌖", render);
})();
