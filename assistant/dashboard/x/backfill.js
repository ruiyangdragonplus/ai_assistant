/* 补消息：档案页「补消息」那一组设置下面的一块。
 *
 * 看上一次补了多少；先看一张清单（每个会话有几条、几条像需求），勾选以后只补选中的；或者不看清单直接补一次。
 * 这里只提请求和显示结果，真正去读钉钉、往实时记录里写的是监听程序。
 *
 * 接口：GET /api/x/backfill/status、GET /api/x/backfill/preview、
 *       POST /api/x/backfill/request {kind, days | since, far}、POST /api/x/backfill/apply {id, convs}。
 * 会话名是真实的群名和人名，只进 textContent。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.api !== "function" || typeof X.el !== "function" || X.backfill) return;
  var el = X.el;

  var FAST_MS = 2500;       // 正在读的时候多久问一次
  var SLOW_MS = 30000;      // 平时多久问一次
  var MODE_NAMES = { auto: "自动补", recheck: "定时对账", manual: "手动补" };

  var S = { root: null, st: null, pv: null, pvId: "", picked: {}, range: "stop", far: false, timer: 0, sending: false, seq: 0 };

  (function loadStyle() {
    try { document.head.appendChild(el("link", { rel: "stylesheet", href: "/x/backfill.css" })); } catch (e) { /* 没有样式也能用 */ }
  })();

  function toast(msg, kind) { if (typeof X.toast === "function") X.toast(msg, kind); }

  // ---------- 取数 ----------
  function refresh() {
    var seq = ++S.seq;
    return X.api("/api/x/backfill/status").then(function (st) {
      if (seq !== S.seq) return;
      S.st = st || { ok: false, msg: "读不到状态" };
      if (!st || !st.ok) { S.pv = null; draw(); plan(); return; }
      return X.api("/api/x/backfill/preview").then(function (r) {
        if (seq !== S.seq) return;
        var pv = r && r.ok ? r.preview : null;
        if (pv && !pv.expired && pv.id !== S.pvId) {         // 新的清单：默认全部勾上
          S.pvId = pv.id;
          S.picked = {};
          (pv.rows || []).forEach(function (row) { S.picked[row.key] = true; });
        }
        if (!pv || pv.expired) { S.pvId = ""; S.picked = {}; }
        S.pv = pv;
        draw();
        plan();
      });
    });
  }

  function working() { return !!(S.st && S.st.ok && (S.st.busy || S.st.waiting)); }

  function plan() {
    clearTimeout(S.timer);
    if (!S.root || !S.root.isConnected) return;               // 不在页面上了就不再问
    S.timer = setTimeout(function () {
      if (S.root && S.root.isConnected && S.root.offsetParent !== null) refresh();
      else plan();
    }, working() ? FAST_MS : SLOW_MS);
  }

  function send(path, body) {
    if (S.sending) return;
    S.sending = true;
    draw();
    X.api(path, body).then(function (r) {
      S.sending = false;
      toast((r && r.msg) || (r && r.ok ? "已提交" : "没有提交成"), r && r.ok ? "" : "err");
      refresh();
    });
  }

  // ---------- 文字 ----------
  function hostText(hours) {
    return "最近 " + hours + " 小时以内的空档，监听程序自己会补收（全补，不分档）。这里的自动补只管更早的那段；手动看清单、勾选不受影响。";
  }

  function lastText(last, looked) {
    if (!last) return looked ? "" : "还没有补过。";
    var head = "上一次（" + (last.t || "") + "，" + (MODE_NAMES[last.mode] || "补") + "）：";
    if (last.error) return head + "没有补成，" + last.error;
    var t = last.totals || {};
    var s = head + "读了 " + (t.conversations || 0) + " 个会话，补回 " + (t.new || 0) + " 条";
    if (t.req) s += "，其中 " + t.req + " 条可能是需求";
    if (t.unread) s += "；还有 " + t.unread + " 个会话没读到";
    if (t.incomplete) s += "；" + t.incomplete + " 个会话没拉全";
    if (last.older_skipped) s += "；更早的没有补";
    return s + "。";
  }

  function lookedText(looked) {
    if (!looked) return "";
    if (looked.error) return "先看看（" + (looked.t || "") + "）没有看成：" + looked.error;
    return "";
  }

  function rowText(row) {
    if (!row.read) return "还没读" + (row.why ? "（" + row.why + "）" : "");
    var s = "共 " + row.total + " 条，实时记录里没有的 " + row.new + " 条";
    if (row.req) s += "，其中 " + row.req + " 条像需求";
    if (!row.complete) s += "，没拉全";
    return s;
  }

  function groupsOf(rows, tiers) {
    var order = ["1", "2", "far", "3", "4"];      // 和读的先后一样：三天以前找我的排在前两档后面
    var names = { far: "三天以前找我的" };
    var by = {};
    rows.forEach(function (row) {
      var k = row.far ? "far" : String(row.tier || 4);
      (by[k] = by[k] || []).push(row);
    });
    return order.filter(function (k) { return by[k]; }).map(function (k) {
      return { key: k, title: names[k] || (tiers && tiers[k]) || ("第 " + k + " 档"), rows: by[k] };
    });
  }

  function pickedKeys() {
    var rows = (S.pv && S.pv.rows) || [];
    return rows.filter(function (row) { return S.picked[row.key]; }).map(function (row) { return row.key; });
  }

  function setPicked(fn) {
    ((S.pv && S.pv.rows) || []).forEach(function (row) { S.picked[row.key] = !!fn(row); });
    draw();
  }

  // ---------- 画 ----------
  function drawControls(st, off) {
    var opts = [{ v: "stop", t: "从上次停下起" }];
    for (var d = 1; d <= (st.max_days || 3); d++) opts.push({ v: String(d), t: "往回 " + d + " 天" });
    var sel = el("select", { cls: "select x-bf-sel", disabled: off, onchange: function () { S.range = sel.value; draw(); } },
      opts.map(function (o) { return el("option", { value: o.v, text: o.t, selected: o.v === S.range }); }));
    sel.value = S.range;
    var canFar = (st.far_days || 0) > (st.max_days || 3) && S.range === String(st.max_days || 3);
    var far = el("input", { type: "checkbox", checked: canFar && S.far, disabled: off || !canFar, onchange: function () { S.far = far.checked; } });
    var body = function (kind) {
      var b = { kind: kind };
      if (S.range === "stop") b.since = "stop";
      else { b.days = Number(S.range); b.far = !!(canFar && S.far); }
      return b;
    };
    return el("div", { cls: "x-bf-ctl" }, [
      sel,
      canFar ? el("label", { cls: "x-bf-far" }, [far, el("span", { text: "也看三天以前找我的（最多往回 " + st.far_days + " 天）" })]) : null,
      el("button", { cls: "btn sm", type: "button", text: "先看看能补多少", disabled: off, onclick: function () { send("/api/x/backfill/request", body("preview")); } }),
      el("button", { cls: "btn sm", type: "button", text: "现在补一次", title: "不看清单，按设置的范围直接补", disabled: off, onclick: function () { send("/api/x/backfill/request", body("run")); } })
    ]);
  }

  function drawList(st, off) {
    var pv = S.pv;
    if (!pv) return null;
    if (pv.expired) return el("div", { cls: "x-note", text: "清单过期了，请重新看一遍。" });
    var rows = pv.rows || [];
    if (!rows.length) return null;
    var keys = pickedKeys();
    var head = pv.cached
      ? "清单（" + (pv.t || "") + "）。读到的内容还保留 " + Math.max(1, Math.ceil((pv.expires_in || 0) / 60)) + " 分钟，勾选以后点「补选中的」，不会再读第二遍。"
      : "下面这些会话还没有补。勾选以后点「补选中的」，会现在去读。";
    var box = el("div", { cls: "x-bf-list" }, [
      el("div", { cls: "x-note", text: head }),
      el("div", { cls: "x-bf-quick" }, [
        el("button", { cls: "x-link", type: "button", text: "全选", onclick: function () { setPicked(function () { return true; }); } }),
        el("button", { cls: "x-link", type: "button", text: "只选找我的", title: "单聊、有人 @ 我的群、三天以前找我的",
          onclick: function () { setPicked(function (row) { return row.far || row.tier <= 2; }); } }),
        el("button", { cls: "x-link", type: "button", text: "全不选", onclick: function () { setPicked(function () { return false; }); } })
      ])
    ]);
    groupsOf(rows, st.tiers).forEach(function (g) {
      box.appendChild(el("div", { cls: "x-bf-group", text: g.title + "（" + g.rows.length + "）" }));
      g.rows.forEach(function (row) {
        var cb = el("input", { type: "checkbox", checked: !!S.picked[row.key], onchange: function () { S.picked[row.key] = cb.checked; draw(); } });
        box.appendChild(el("label", { cls: "x-bf-row" + (row.read && !row.new ? " x-bf-dim" : "") }, [
          cb,
          el("span", { cls: "x-bf-name", text: row.name || (row.type === "group" ? "没有名字的群" : "单聊") }),
          row.at ? el("span", { cls: "x-bf-tag", text: "@ 我" }) : null,
          el("span", { cls: "x-bf-num", text: rowText(row) })
        ]));
      });
    });
    box.appendChild(el("div", { cls: "x-bf-ctl" }, [
      el("button", { cls: "btn sm", type: "button", text: "补选中的（" + keys.length + " 个会话）", disabled: off || !keys.length,
        onclick: function () { send("/api/x/backfill/apply", { id: pv.id, convs: pickedKeys() }); } })
    ]));
    return box;
  }

  function draw() {
    if (!S.root) return;
    var st = S.st;
    S.root.textContent = "";
    if (!st) { S.root.appendChild(el("div", { cls: "x-note", text: "读取中…" })); return; }
    if (!st.ok) {
      S.root.appendChild(el("div", { cls: "x-note", text: st.enabled === false
        ? "打开上面的开关以后，这里可以看上一次补了多少，也可以先看清单、勾选了再补。"
        : (st.msg || "读不到状态") }));
      return;
    }
    var off = S.sending || working() || !st.alive;
    var lines = [];
    if (!st.alive) lines.push(el("div", { cls: "x-set-err", text: "监听程序没有在跑，现在补不了。" }));
    var lt = lastText(st.last, st.looked);
    if (lt) lines.push(el("div", { cls: "x-bf-last", text: lt }));
    if (st.host_fill_hours > 0) lines.push(el("div", { cls: "x-note", text: hostText(st.host_fill_hours) }));
    var lk = lookedText(st.looked);
    if (lk) lines.push(el("div", { cls: "x-set-err", text: lk }));
    ((st.last && st.last.notes) || []).concat((st.looked && st.looked.notes) || []).slice(0, 4).forEach(function (n) {
      lines.push(el("div", { cls: "x-note", text: n }));
    });
    if (st.notice && st.notice.msg) lines.push(el("div", { cls: "x-set-err", text: st.notice.msg }));
    if (st.busy) {
      var b = st.busy;
      lines.push(el("div", { cls: "x-bf-busy", text: "正在" + (b.phase || "读") + (b.total ? "：第 " + Math.min(b.total, (b.done || 0) + 1) + " 个，共 " + b.total + " 个" : "…") }));
    } else if (st.waiting) {
      lines.push(el("div", { cls: "x-bf-busy", text: "已经交给监听程序，等它开始…" }));
    }
    lines.forEach(function (n) { S.root.appendChild(n); });
    S.root.appendChild(drawControls(st, off));
    var list = drawList(st, off);
    if (list) S.root.appendChild(list);
  }

  // 档案页画到「补消息」这一组时调用，返回要放进去的那一块
  function panel() {
    if (!S.root) S.root = el("div", { cls: "x-bf" });
    draw();
    setTimeout(refresh, 0);        // 等它被放进页面以后再取数
    return S.root;
  }

  X.backfill = { panel: panel, refresh: refresh, lastText: lastText, hostText: hostText, rowText: rowText, groupsOf: groupsOf };
})();
