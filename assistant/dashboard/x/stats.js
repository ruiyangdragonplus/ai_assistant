/* 成效页：一周下来，助手接住了多少、要我管多少、出没出事。
 *
 * 从上到下：标题行（切周、重算）→ 三个大数 → 待分类 → 明细 → 设置（折叠）。
 * 另外包一层面板现有的「放弃」「停止」：操作成功以后在右下角问一句原因，不选也不拦。
 *
 * 数据只来自本页面的接口：/api/x/stats/week、/api/x/stats/classify、/api/x/stats/rebuild、
 * /api/x/conf、/api/x/observe/run。各代号的中文名由接口的 names 给，这里只写代号和顺序。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.stats) return;

  var el = X.el;
  var SVG_NS = "http://www.w3.org/2000/svg";       // SVG 的命名空间标识（建元素时要给），不是网络地址

  // ---------- 代号和顺序 ----------
  var OUTCOME_PICK = ["clarified", "handed_off", "done_by_others", "invalid", "wrong"];    // 可以选的结果分类
  var OUTCOME_ALL = ["done"].concat(OUTCOME_PICK);
  var REASON_PICK = ["did_it_myself", "testing", "too_slow", "misassigned"];               // 取消原因
  var BY_SHOWN = ["approve", "rework", "edit", "takeover", "abandon"];                     // 介入种类的显示顺序
  var RUNGS = ["1", "2", "3", "4"];
  var CONF_GROUPS = [
    { prefix: "observe.", title: "旁观采集", run: true },
    { prefix: "stats.", title: "每周汇总" }
  ];
  var OBSERVE_SWITCH = "observe.enabled";
  var REJECT_FN = "quickReject";                   // 面板里「放弃」按钮调用的全局函数
  var CANCEL_FN = "cancelTask";                    // 面板里「停止」按钮调用的全局函数

  var FRESH_MS = 60 * 1000;                        // 成效页开着时，多久重取一次
  var BADGE_MS = 5 * 60 * 1000;                    // 成效页没开着时，多久为角标取一次
  var STUCK_MS = 30 * 1000;                        // 一次请求这么久没回来就不再等它
  var ASK_MS = 20 * 1000;                          // 小条多久没点自动消失
  var WATCH_MS = 20 * 1000;                        // 点了放弃 / 停止以后，等多久看任务是不是真的结束了
  var CLOSED_WINDOW_MS = 5 * 60 * 1000;            // 任务的结束时间离这次操作多近才算是这次操作造成的
  var NONE = "暂无数据";

  var S = {
    root: null, h: null, body: null, setBox: null,
    week: null,              // 正在看哪一周；null 是本周
    thisWeek: "",            // 后台说的本周
    data: null,              // 正在看的这一周，接口最近一次的结果
    err: "",
    sig: "",                 // 已经画出来的数据的指纹，数据没变就不重画
    names: {},
    pending: 0,              // 待分类有几件
    loading: false, loadStart: 0, loadedAt: 0, seq: 0, busy: 0,
    conf: null, confLoading: false, rows: {}, run: null
  };

  // ---------- 小工具 ----------
  function note(what, err) {
    try { console.warn("[CSMX] 成效页：" + what, err === undefined ? "" : err); } catch (e) { /* 没有控制台也不要紧 */ }
  }

  function num(v) { return typeof v === "number" && isFinite(v); }
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function cnt(v) { return num(v) ? String(v) : "—"; }

  function trim1(v) {
    var s = v.toFixed(1);
    return s.slice(-2) === ".0" ? s.slice(0, -2) : s;
  }

  // 比率在接口里是 0 到 1 的小数
  function pct(v) { return num(v) ? trim1(v * 100) + "%" : ""; }
  function money(v) { return num(v) ? "$" + v.toFixed(2) : ""; }

  function dur(sec) {
    if (!num(sec) || sec < 0) return "";
    var m = Math.round(sec / 60);
    if (m < 1) return "不到 1 分";
    var h = Math.floor(m / 60);
    return h ? h + " 小时 " + (m % 60) + " 分" : m + " 分";
  }

  // 预估偏差按「实际 ÷ 预估 − 1」理解：正数是比预估慢
  function bias(v) {
    if (!num(v)) return "";
    var p = Math.round(Math.abs(v) * 100);
    if (p < 1) return "和预估基本一致";
    return (v > 0 ? "比预估慢 " : "比预估快 ") + p + "%";
  }

  function toDate(v) {
    var d = null;
    if (num(v)) d = new Date(v < 1e11 ? v * 1000 : v);                 // 秒或毫秒
    else if (typeof v === "string" && v) {
      if (/^\d+(\.\d+)?$/.test(v)) return toDate(Number(v));
      d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(v) ? v + "T00:00:00" : v);
    }
    return d && !isNaN(d.getTime()) ? d : null;
  }

  function mmdd(d) { return two(d.getMonth() + 1) + "-" + two(d.getDate()); }

  function stamp(v) {
    var d = toDate(v);
    return d ? mmdd(d) + " " + two(d.getHours()) + ":" + two(d.getMinutes()) : "";
  }

  function nm(group, code) {
    var g = S.names && S.names[group];
    var v = g ? g[code] : null;
    return v === null || v === undefined || v === "" ? String(code) : String(v);
  }

  // 固定顺序在前；接口的 names 里要是多出别的代号，接在后面
  function pickCodes(group, first, skip) {
    var out = first.slice();
    var g = (S.names && S.names[group]) || {};
    Object.keys(g).forEach(function (k) {
      if (out.indexOf(k) < 0 && skip.indexOf(k) < 0) out.push(k);
    });
    return out;
  }

  function fill(node, kids) {
    while (node.firstChild) node.removeChild(node.firstChild);
    (kids || []).forEach(function (k) {
      if (k === null || k === undefined || k === false) return;
      node.appendChild(typeof k === "object" && k.nodeType ? k : document.createTextNode(String(k)));
    });
    return node;
  }

  function svgEl(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    for (var k in attrs) {
      if (Object.prototype.hasOwnProperty.call(attrs, k)) node.setAttribute(k, String(attrs[k]));
    }
    return node;
  }

  function panel(title, sub, body, flush) {
    return el("div", { cls: "panel" }, [
      el("div", { cls: "panel-hd" }, [el("h2", null, title), sub ? el("span", { cls: "sub", text: sub }) : null]),
      el("div", { cls: "panel-bd" + (flush ? " flush" : "") }, body)
    ]);
  }

  // ---------- 周：按 ISO 周算（周一开头，标签形如 2026-W52） ----------
  function isoWeek(date) {
    var d = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    d.setDate(d.getDate() + 3 - (d.getDay() + 6) % 7);                  // 这一周的周四，它在哪年这周就算哪年
    var year = d.getFullYear();
    var jan4 = new Date(year, 0, 4);                                    // 1 月 4 日一定在第 1 周
    var week = 1 + Math.round(((d.getTime() - jan4.getTime()) / 86400000 - 3 + (jan4.getDay() + 6) % 7) / 7);
    return { year: year, week: week };
  }

  function labelOf(date) {
    var w = isoWeek(date);
    return w.year + "-W" + two(w.week);
  }

  function mondayOf(label) {
    var m = /^(\d{4})-W(\d{1,2})$/.exec(String(label || ""));
    if (!m) return null;
    var jan4 = new Date(Number(m[1]), 0, 4);
    var first = new Date(Number(m[1]), 0, 4 - (jan4.getDay() + 6) % 7);    // 第 1 周的周一
    return new Date(first.getFullYear(), first.getMonth(), first.getDate() + (Number(m[2]) - 1) * 7);
  }

  function shiftWeek(label, n) {
    var mon = mondayOf(label);
    return mon ? labelOf(new Date(mon.getFullYear(), mon.getMonth(), mon.getDate() + 7 * n)) : "";
  }

  function weekNo(label) {
    var m = /W(\d{1,2})$/.exec(String(label || ""));
    return m ? Number(m[1]) : 0;
  }

  function weekShort(label) {
    var n = weekNo(label);
    return n ? "第 " + n + " 周" : String(label || "");
  }

  function isBefore(a, b) {
    var ma = mondayOf(a), mb = mondayOf(b);
    return ma && mb ? ma.getTime() < mb.getTime() : String(a) < String(b);
  }

  function weekRange(label, cur) {
    var a = cur ? toDate(cur.start) : null;
    var b = cur ? toDate(cur.end) : null;
    if (a && b && b.getTime() > a.getTime()) {
      b = new Date(b.getTime() - 1000);                                  // 结束时间是下周一零点，显示成周日
    } else {
      a = mondayOf(label);
      b = a ? new Date(a.getFullYear(), a.getMonth(), a.getDate() + 6) : null;
    }
    return a && b ? mmdd(a) + " 至 " + mmdd(b) : "";
  }

  function shownWeek() {
    var d = S.data;
    return (d && (d.week || (d.current && d.current.week))) || S.week || S.thisWeek || "";
  }

  // ---------- 取数 ----------
  function weekPath(week) {
    return "/api/x/stats/week" + (week ? "?week=" + encodeURIComponent(week) : "");
  }

  function load() {
    var want = S.week;
    var seq = ++S.seq;
    S.loading = true;
    S.loadStart = Date.now();
    paintHead();
    return X.api(weekPath(want)).then(function (r) {
      if (seq !== S.seq) return;                     // 期间又切了周或又取了一次，这次的结果不要了
      S.loading = false;
      S.loadedAt = Date.now();
      if (r && r.ok === true && r.current && typeof r.current === "object") {
        S.err = "";
        S.data = r;
        if (r.names && typeof r.names === "object") S.names = r.names;
        if (!want) S.thisWeek = r.week || r.current.week || S.thisWeek;
        S.pending = Array.isArray(r.unclassified) ? r.unclassified.length : 0;
      } else {
        S.err = String((r && r.msg) || "成效数据读不到");
      }
      paint();
      X.badges();
    });
  }

  function isVisible() {
    return !!(S.root && S.root.classList && S.root.classList.contains("active"));
  }

  // ---------- 标题行 ----------
  function buildHead() {
    var h = {};
    h.title = el("span", { cls: "x-week-title" });
    h.range = el("span", { cls: "x-week-range mono" });
    h.prev = el("button", { cls: "btn sm", type: "button", title: "上一周", text: "‹ 上一周" });
    h.next = el("button", { cls: "btn sm", type: "button", title: "下一周", text: "下一周 ›" });
    h.redo = el("button", { cls: "btn sm", type: "button", title: "按流水把这一周重新算一遍", text: "重算" });
    h.note = el("span", { cls: "x-note" });
    h.prev.onclick = function () { go(-1); };
    h.next.onclick = function () { go(1); };
    h.redo.onclick = rebuild;
    S.h = h;
    return el("div", { cls: "panel" }, el("div", { cls: "x-week" }, [
      el("div", { cls: "x-week-nav" }, [h.prev, h.title, h.range, h.next]),
      el("div", { cls: "x-week-acts" }, [h.note, h.redo])
    ]));
  }

  function paintHead() {
    var h = S.h;
    if (!h) return;
    var label = shownWeek();
    var n = weekNo(label);
    h.title.textContent = n ? "第 " + n + " 周" : "本周";
    h.title.setAttribute("title", label);
    h.range.textContent = weekRange(label, S.data && S.data.current);
    h.prev.disabled = S.loading || !label;
    h.next.disabled = S.loading || !S.week;                  // 已经是本周就不能再往后
    h.redo.disabled = S.loading || S.busy > 0 || !label;
    var failed = !S.loading && !!S.err && !!S.data;
    var gen = S.data && S.data.current ? stamp(S.data.current.generated_ts) : "";
    h.note.textContent = S.loading ? "正在读取…" : (failed ? "刷新失败：" + S.err : (gen ? "算于 " + gen : ""));
    h.note.className = "x-note" + (failed ? " x-bad" : "");
  }

  function go(n) {
    var cur = shownWeek();
    var prevLabel = S.data && S.data.previous && S.data.previous.week;
    var target = n < 0 ? (prevLabel || shiftWeek(cur, -1)) : shiftWeek(cur, 1);
    if (!target) return;
    if (!S.thisWeek || !isBefore(target, S.thisWeek)) target = null;     // 最多到本周
    S.week = target;
    S.data = null;
    S.err = "";
    S.sig = "";
    paint();
    load();
  }

  function rebuild() {
    var label = shownWeek();
    if (!label) return;
    S.busy++;
    paintHead();
    X.api("/api/x/stats/rebuild", { week: label }).then(function (r) {
      S.busy--;
      var ok = !!r && r.ok === true;
      X.toast(ok ? "已重算" : String((r && r.msg) || "重算失败"), ok ? "" : "err");
      load();
    });
  }

  // ---------- 整页 ----------
  function build(root) {
    S.root = root;
    S.body = el("div", { cls: "x-stats-body" });
    fill(root, [buildHead(), S.body, buildSettings()]);
    S.sig = "";
  }

  function signature(d) {
    try {
      return JSON.stringify(d, function (k, v) { return k === "generated_ts" ? undefined : v; });
    } catch (e) {
      return String(Date.now());
    }
  }

  function paint() {
    if (!S.root || !S.body) return;                  // 成效页还没打开过：只有角标要更新
    paintHead();
    var d = S.data;
    if (!d) {
      S.sig = "";
      if (S.err) {
        var again = el("button", { cls: "btn sm", type: "button", text: "重试" });
        again.onclick = function () { load(); };
        fill(S.body, [el("div", { cls: "panel" }, el("div", { cls: "empty" }, [S.err, "　", again]))]);
      } else {
        fill(S.body, [el("div", { cls: "panel" }, el("div", { cls: "empty", text: "正在读取…" }))]);
      }
      return;
    }
    var sig = signature(d);
    if (sig === S.sig) return;
    S.sig = sig;
    fill(S.body, [big3(d), pendingPanel(d), details(d)]);
  }

  // CSMX 在成效页每次显示、以及面板数据刷新后（成效页是当前视图时）调用
  function render(root) {
    if (S.root !== root || !S.body) build(root);
    paint();
    if (S.loading && Date.now() - S.loadStart > STUCK_MS) S.loading = false;
    if (!S.loading && !S.busy && Date.now() - S.loadedAt > FRESH_MS) load();
  }

  // ---------- 三个大数 ----------
  // 与上周的差：接口给了就用接口的，没给而两周都有值就自己减，否则没有
  function diff(given, cur, prev) {
    if (num(given)) return given;
    if (num(cur) && num(prev)) return cur - prev;
    return null;
  }

  function rateDelta(dv) {
    if (!num(dv)) return null;
    var pp = dv * 100;
    if (Math.abs(pp) < 0.05) return { text: "与上周持平", tone: "" };
    return { text: "比上周 " + (pp > 0 ? "+" : "-") + trim1(Math.abs(pp)) + " 个百分点", tone: pp > 0 ? "good" : "bad" };
  }

  function countDelta(dv, lead, unit, moreIsBad) {
    if (!num(dv)) return null;
    if (dv === 0) return { text: lead + "与上周持平", tone: "" };
    return {
      text: lead + "比上周 " + (dv > 0 ? "+" : "-") + trim1(Math.abs(dv)) + " " + unit,
      tone: moreIsBad ? (dv > 0 ? "bad" : "good") : ""
    };
  }

  // 走势：一条折线加数据点，空值断开。横向拉伸到卡片宽度，线宽和点的大小不跟着拉伸。
  function spark(series, fmt, markWeek) {
    var W = 100, H = 46, PX = 5, PY = 8;
    var vals = series.filter(function (p) { return num(p.v); }).map(function (p) { return p.v; });
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    var n = series.length;
    function px(i) { return (n <= 1 ? W / 2 : PX + (W - 2 * PX) * i / (n - 1)).toFixed(2); }
    function py(v) { return (hi === lo ? H / 2 : PY + (H - 2 * PY) * (1 - (v - lo) / (hi - lo))).toFixed(2); }

    var svg = svgEl("svg", { "class": "x-spark", viewBox: "0 0 " + W + " " + H, preserveAspectRatio: "none", role: "img" });
    var path = "", pen = false;
    series.forEach(function (p, i) {
      if (!num(p.v)) { pen = false; return; }
      path += (pen ? "L" : "M") + px(i) + " " + py(p.v);
      pen = true;
    });
    svg.appendChild(svgEl("path", { "class": "x-spark-line", d: path }));
    series.forEach(function (p, i) {
      if (!num(p.v)) return;
      var dot = svgEl("path", {
        "class": "x-spark-dot" + (markWeek && p.week === markWeek ? " x-on" : ""),
        d: "M" + px(i) + " " + py(p.v) + "h0.01"
      });
      var tip = svgEl("title", {});
      tip.textContent = weekShort(p.week) + "：" + fmt(p.v);
      dot.appendChild(tip);
      svg.appendChild(dot);
    });
    return svg;
  }

  function trendBlock(trend, field, fmt, markWeek) {
    var series = trend.map(function (t) { return { week: t ? t.week : "", v: t ? t[field] : null }; });
    if (!series.some(function (p) { return num(p.v); })) {
      return el("div", { cls: "x-spark-none", text: "还没有走势数据" });
    }
    return el("div", { cls: "x-trend" }, [
      spark(series, fmt, markWeek),
      el("div", { cls: "x-spark-cap" }, [
        el("span", { text: weekShort(series[0].week) }),
        el("span", { text: "最近 " + series.length + " 周" }),
        el("span", { text: weekShort(series[series.length - 1].week) })
      ])
    ]);
  }

  function incidentList(list) {
    if (!Array.isArray(list) || !list.length) return null;
    return el("div", { cls: "x-inc" }, list.map(function (it) {
      it = it || {};
      return el("div", { cls: "x-inc-row" }, [
        el("span", { cls: "x-inc-when mono", text: stamp(it.ts) || "—" }),
        el("span", { cls: "x-inc-proj", text: it.project || it.item || "" }),
        el("span", { cls: "x-inc-note", text: it.note || "没有说明" })
      ]);
    }));
  }

  // o: {label, value, unit, tone, wordy, sub: [几行小字], delta, deltaExtra, trend, more}
  function bigCard(o) {
    var val = o.value
      ? el("div", { cls: "x-big-val" + (o.tone ? " x-" + o.tone : "") + (o.wordy ? " x-wordy" : "") },
        [el("span", { text: o.value }), o.unit ? el("span", { cls: "x-big-unit", text: o.unit }) : null])
      : el("div", { cls: "x-big-val x-none", text: NONE });
    var kids = [el("div", { cls: "x-big-lbl", text: o.label }), val];
    (o.sub || []).forEach(function (line, i) {
      if (line) kids.push(el("div", { cls: "x-big-sub" + (i ? " x-dim" : ""), text: line }));
    });
    if (o.delta || o.deltaExtra) {
      kids.push(el("div", { cls: "x-delta" }, [
        o.delta ? el("span", { cls: o.delta.tone ? "x-" + o.delta.tone : "", text: o.delta.text }) : null,
        o.delta && o.deltaExtra ? " · " : null,
        o.deltaExtra ? el("span", { text: o.deltaExtra.text }) : null
      ]));
    }
    kids.push(o.trend);
    kids.push(o.more);
    return el("div", { cls: "x-big" }, kids);
  }

  function big3(d) {
    var cur = d.current || {}, prev = d.previous || {}, delta = d.delta || {};
    var trend = Array.isArray(d.trend) ? d.trend : [];
    var mark = d.week || cur.week || "";
    var caught = cur.caught || {}, att = cur.attention || {}, inc = cur.incidents || {};
    var pc = prev.caught || {}, pa = prev.attention || {}, pi = prev.incidents || {};

    var c1 = bigCard({
      label: "接住了多少",
      value: pct(caught.rate), unit: "由助手完成",
      sub: [
        "助手完成 " + cnt(caught.assistant) + " 件 · 入口内完成 " + cnt(caught.assisted) + " 件 · 手动 " + cnt(caught.manual) + " 件",
        num(caught.entry_rate) ? "算上入口内完成的：" + pct(caught.entry_rate) : ""
      ],
      delta: rateDelta(diff(delta.caught_rate, caught.rate, pc.rate)),
      trend: trendBlock(trend, "caught_rate", pct, mark)
    });

    var by = att.by && typeof att.by === "object" ? att.by : null;
    var kinds = BY_SHOWN.map(function (k) {
      return nm("bys", k) + " " + (by ? (num(by[k]) ? by[k] : 0) : "—");
    });
    if (by) {
      Object.keys(by).forEach(function (k) {
        if (BY_SHOWN.indexOf(k) < 0 && num(by[k]) && by[k] > 0) kinds.push(nm("bys", k) + " " + by[k]);
      });
    }
    var c2 = bigCard({
      label: "要我管多少",
      value: pct(att.first_pass_rate), unit: "一次通过",
      sub: [
        "介入 " + cnt(att.interventions) + " 次（" + kinds.join(" · ") + "）",
        num(att.judged) && num(att.passed) ? "算进这个比率的 " + att.judged + " 件里，" + att.passed + " 件一次通过" : ""
      ],
      delta: rateDelta(diff(delta.first_pass_rate, att.first_pass_rate, pa.first_pass_rate)),
      deltaExtra: countDelta(diff(delta.interventions, att.interventions, pa.interventions), "介入", "次", false),
      trend: trendBlock(trend, "first_pass_rate", pct, mark)
    });

    var n = inc.count;
    var c3 = bigCard({
      label: "出没出事",
      value: !num(n) ? "" : (n === 0 ? "没有事故" : String(n)),
      unit: num(n) && n > 0 ? "起事故" : "",
      tone: num(n) ? (n === 0 ? "good" : "bad") : "",
      wordy: n === 0,
      sub: [],
      delta: countDelta(diff(delta.incidents, n, pi.count), "", "起", true),
      trend: trendBlock(trend, "incidents", function (v) { return v + " 起"; }, mark),
      more: num(n) && n > 0 ? incidentList(inc.list) : null
    });

    return el("div", { cls: "x-big3" }, [c1, c2, c3]);
  }

  // ---------- 待分类 ----------
  function needOf(it) {
    if (it.need === "reason" || it.need === "outcome") return it.need;
    return it.end === "cancelled" ? "reason" : "outcome";
  }

  function choicesFor(need) {
    return need === "reason"
      ? { group: "reasons", codes: pickCodes("reasons", REASON_PICK, []) }
      : { group: "outcomes", codes: pickCodes("outcomes", OUTCOME_PICK, ["done"]) };
  }

  function classify(body) {
    return X.api("/api/x/stats/classify", body);
  }

  function dropPending(item) {
    if (S.data && Array.isArray(S.data.unclassified)) {
      S.data.unclassified = S.data.unclassified.filter(function (u) { return !u || u.item !== item; });
      S.pending = S.data.unclassified.length;
    }
    S.sig = "";
    paint();
    X.badges();
  }

  function pendingRow(it) {
    it = it || {};
    var need = needOf(it);
    var pick = choicesFor(need);
    var meta = [];
    if (it.project) meta.push(el("span", { text: it.project }));
    if (it.kind) meta.push(el("span", { text: nm("kinds", it.kind) }));
    var when = stamp(it.closed_ts);
    if (when) meta.push(el("span", { cls: "mono", text: when + " 结束" }));
    if (it.title && it.item) meta.push(el("span", { cls: "mono x-item-id", text: it.item }));

    var btns = pick.codes.map(function (code) {
      var b = el("button", { cls: "btn sm", type: "button", text: nm(pick.group, code), disabled: !it.item });
      b.onclick = function () { choose(code); };
      return b;
    });
    var row = el("div", { cls: "row" }, [
      el("div", { cls: "row-main" }, [
        el("div", { cls: "row-title" }, [
          it.end ? el("span", { cls: "tag", text: nm("ends", it.end) }) : null,
          el("span", { text: it.title || it.item || "（没有标题）" })
        ]),
        el("div", { cls: "row-meta" }, meta)
      ]),
      el("div", { cls: "x-acts" }, btns)
    ]);

    function lock(on) {
      btns.forEach(function (b) { b.disabled = on; });
    }

    function choose(code) {
      var body = { item: it.item };
      body[need] = code;
      lock(true);
      S.busy++;
      classify(body).then(function (r) {
        S.busy--;
        if (r && r.ok === true) {
          X.toast("已记为「" + nm(pick.group, code) + "」");
          dropPending(it.item);              // 这一行先拿掉
          load();                            // 再把数字刷新一遍
        } else {
          lock(false);
          X.toast(String((r && r.msg) || "没有记上，稍后再试"), "err");
        }
      });
    }
    return row;
  }

  function pendingPanel(d) {
    var list = Array.isArray(d.unclassified) ? d.unclassified : [];
    if (!list.length) return null;
    return panel(
      ["待分类 ", el("span", { cls: "tag amber", text: String(list.length) })],
      "放弃或停止时没选原因的；不选不进比率的分母",
      list.map(pendingRow), true);
  }

  // ---------- 明细 ----------
  // rows: [{label, n, cls}]；条的长度按件数比例，最多的那一条占满
  function bars(rows) {
    var max = 0, total = 0;
    rows.forEach(function (r) {
      var n = num(r.n) ? r.n : 0;
      total += n;
      if (n > max) max = n;
    });
    return el("div", { cls: "x-bars" }, rows.map(function (r) {
      var n = num(r.n) ? r.n : 0;
      var bar = el("div", { cls: "x-bar-fill" + (r.cls ? " " + r.cls : "") });
      bar.style.width = (max > 0 && n > 0 ? Math.max(2, n / max * 100) : 0).toFixed(1) + "%";
      return el("div", { cls: "x-bar-row" }, [
        el("span", { cls: "x-bar-lbl", text: r.label, title: r.label }),
        el("div", { cls: "x-bar-track" }, bar),
        el("span", { cls: "x-bar-num", text: n + " 件" + (total > 0 ? " · " + Math.round(n / total * 100) + "%" : "") })
      ]);
    }));
  }

  function outcomePanel(cur) {
    var o = cur.outcomes;
    if (!o || typeof o !== "object") return panel("结果分类", "", el("div", { cls: "empty", text: NONE }));
    var rows = OUTCOME_ALL.map(function (code) {
      return { label: nm("outcomes", code), n: o[code], cls: code === "wrong" ? "x-warn" : "" };
    });
    rows.push({ label: "待分类", n: o.unclassified, cls: "x-dim" });
    var kids = [bars(rows)];
    var c = cur.cancelled;
    if (c && num(c.total) && c.total > 0) {
      var rs = c.reasons && typeof c.reasons === "object" ? c.reasons : {};
      var parts = pickCodes("reasons", REASON_PICK, []).map(function (code) {
        return nm("reasons", code) + " " + (num(rs[code]) ? rs[code] : 0);
      });
      if (num(c.unclassified)) parts.push("没选原因 " + c.unclassified);
      kids.push(el("div", { cls: "x-foot", text: "另有 " + c.total + " 件是中途停止的：" + parts.join(" · ") }));
    }
    return panel("结果分类", "本周结束的事各落在哪一类", kids);
  }

  function rungPanel(cur) {
    var r = cur.rungs;
    if (!r || typeof r !== "object") return panel("阶梯分布", "", el("div", { cls: "empty", text: NONE }));
    return panel("阶梯分布", "本周结束的事各在哪一级", bars(RUNGS.map(function (k) {
      return { label: k + " 级 · " + nm("rungs", k), n: r[k], cls: "" };
    })));
  }

  function fact(label, value, sub) {
    return el("div", { cls: "x-fact" }, [
      el("span", { cls: "x-fact-lbl", text: label }),
      el("span", { cls: "x-fact-val" + (value ? "" : " x-none"), text: value || NONE }),
      sub ? el("span", { cls: "x-fact-sub", text: sub }) : null
    ]);
  }

  function timePanel(cur) {
    var t = cur.duration || {};
    return panel("时长", "从接单到完成", el("div", { cls: "x-facts" }, [
      fact("中位时长", dur(t.median_s), ""),
      fact("预估偏差", bias(t.est_bias), "没有预估的事不算")
    ]));
  }

  function costPanel(cur) {
    var c = cur.cost || {};
    return panel("花费", "美元", el("div", { cls: "x-facts" }, [
      fact("本周总花费", money(c.total), ""),
      fact("每件完成事项平均", money(c.per_done), ""),
      fact("对话", money((cur.chat || {}).cost), ((cur.chat || {}).turns || 0) + " 轮，不算在上面的总花费里")
    ]));
  }

  function topRow(name, project, right) {
    return el("div", { cls: "x-top-row" }, [
      el("span", { cls: "x-top-name" }, [name, project ? el("span", { cls: "x-top-proj", text: " · " + project }) : null]),
      el("span", { cls: "x-top-num", text: right })
    ]);
  }

  function effortPanel(cur) {
    var list = Array.isArray(cur.top_effort) ? cur.top_effort.slice(0, 3) : [];
    var body = list.length
      ? list.map(function (t) {
        t = t || {};
        return topRow(t.op ? nm("ops", t.op) : "没有标明类型", t.project, "介入 " + cnt(t.interventions) + " 次 · " + cnt(t.items) + " 件");
      })
      : el("div", { cls: "empty", text: "本周没有需要介入的事" });
    return panel("本周最费手的三类事", "按介入次数", body, true);
  }

  function manualPanel(cur, d) {
    var list = Array.isArray(cur.top_manual) ? cur.top_manual.slice(0, 3) : [];
    var off = d.observe && d.observe.enabled === false;
    var body = list.length
      ? list.map(function (t) {
        t = t || {};
        return topRow(t.kind ? nm("kinds", t.kind) : "没有标明类别", t.project, cnt(t.items) + " 件");
      })
      : el("div", { cls: "empty", text: off ? "旁观采集没有打开，手动做的事采不到（在下面的设置里打开）" : "本周没有采到手动做的事" });
    return panel("本周手动做的前三类事", "助手没接住的", body, true);
  }

  function details(d) {
    var cur = d.current || {};
    return el("div", { cls: "grid-2" }, [
      outcomePanel(cur), rungPanel(cur),
      timePanel(cur), costPanel(cur),
      effortPanel(cur), manualPanel(cur, d)
    ]);
  }

  // ---------- 设置（折叠，点开才读） ----------
  function buildSettings() {
    var box = el("div", { cls: "x-set" });
    var det = el("details", { cls: "fold x-fold" }, [
      el("summary", null, [
        el("span", { text: "设置" }),
        el("span", { cls: "x-fold-hint", text: CONF_GROUPS.map(function (g) { return g.title; }).join("、") })
      ]),
      box
    ]);
    det.addEventListener("toggle", function () {
      if (det.open && !S.conf && !S.confLoading) loadConf(false);
    });
    S.setBox = box;
    S.conf = null;
    S.rows = {};
    S.run = null;
    return el("div", { cls: "panel" }, det);
  }

  function confItem(key) {
    var list = S.conf || [];
    for (var i = 0; i < list.length; i++) if (list[i] && list[i].key === key) return list[i];
    return null;
  }

  // 旁观采集的总开关：设置读过了看设置，没读过看周数据里带的，都没有就是不知道
  function observeOn() {
    var it = confItem(OBSERVE_SWITCH);
    if (it && typeof it.value === "boolean") return it.value;
    var o = S.data && S.data.observe;
    return o && typeof o.enabled === "boolean" ? o.enabled : null;
  }

  // quiet：悄悄重读，只把每一项的「来自」和值更新过来，不重画表单
  function loadConf(quiet) {
    S.confLoading = true;
    if (!quiet) fill(S.setBox, [el("div", { cls: "empty", text: "正在读取设置…" })]);
    return X.api("/api/x/conf").then(function (r) {
      S.confLoading = false;
      if (!r || r.ok !== true || !Array.isArray(r.items)) {
        if (quiet) return false;
        var again = el("button", { cls: "btn sm", type: "button", text: "重试" });
        again.onclick = function () { loadConf(false); };
        fill(S.setBox, [el("div", { cls: "empty" }, [String((r && r.msg) || "设置读不到"), "　", again])]);
        return false;
      }
      S.conf = r.items;
      if (quiet) syncConf(); else paintConf();
      return true;
    });
  }

  function paintConf() {
    var kids = [];
    S.rows = {};
    S.run = null;
    CONF_GROUPS.forEach(function (g) {
      var items = S.conf.filter(function (it) {
        return it && typeof it.key === "string" && it.key.indexOf(g.prefix) === 0;
      });
      if (!items.length) return;
      // 总开关排最前，其余按接口给的顺序
      var first = items.filter(function (it) { return /\.enabled$/.test(it.key); });
      var rest = items.filter(function (it) { return !/\.enabled$/.test(it.key); });
      kids.push(el("div", { cls: "x-set-title", text: g.title }));
      first.concat(rest).forEach(function (it) {
        var row = confRow(it);
        S.rows[it.key] = row;
        kids.push(row.node);
      });
      if (g.run) kids.push(runRow());
    });
    if (!kids.length) kids.push(el("div", { cls: "empty", text: "这里暂时没有可以设置的项" }));
    fill(S.setBox, kids);
    if (S.run) S.run.sync();
  }

  function syncConf() {
    (S.conf || []).forEach(function (it) {
      var row = it && S.rows[it.key];
      if (row) row.update(it);
    });
    if (S.run) S.run.sync();
  }

  // 按类型给控件：bool 开关，int / float 数字框，str 文本框，choice 下拉；别的类型只显示不能改。
  // 返回 {node, set(值), lock(真假), idle()}；用户改了调 onChange(新值)，填得不像样调 onBad(原因)。
  function makeControl(item, onChange, onBad) {
    var kind = item.kind;
    var name = item.label || item.key;
    var input = null, node = null, locked = false;
    var set = function () {};

    if (kind === "bool") {
      input = el("input", { type: "checkbox", "aria-label": name });
      node = el("label", { cls: "x-switch" }, [input, el("span", { cls: "x-switch-track" })]);
      set = function (v) { input.checked = v === true; };
      input.addEventListener("change", function () { onChange(!!input.checked); });
    } else if (kind === "int" || kind === "float") {
      input = node = el("input", { cls: "input mono", type: "number", step: kind === "int" ? "1" : "any", "aria-label": name });
      set = function (v) { input.value = num(v) ? String(v) : ""; };
      input.addEventListener("change", function () {
        var raw = String(input.value === null || input.value === undefined ? "" : input.value).trim();
        var n = raw === "" ? NaN : Number(raw);
        if (num(n)) onChange(n); else onBad("要填数字");
      });
    } else if (kind === "str") {
      input = node = el("input", { cls: "input", type: "text", "aria-label": name });
      set = function (v) { input.value = v === null || v === undefined ? "" : String(v); };
      input.addEventListener("change", function () { onChange(String(input.value)); });
    } else if (kind === "choice" && Array.isArray(item.choices)) {
      var choices = item.choices;
      input = node = el("select", { cls: "select", "aria-label": name }, choices.map(function (c, i) {
        return el("option", { value: String(i), text: String(c) });
      }));
      set = function (v) { input.value = String(choices.indexOf(v)); };
      input.addEventListener("change", function () {
        var i = Number(input.value);
        if (i >= 0 && i < choices.length) onChange(choices[i]);
      });
    } else {
      node = el("span", { cls: "x-set-raw mono", title: "这一项不能在这里改" });
      set = function (v) {
        var s;
        try { s = JSON.stringify(v); } catch (e) { s = String(v); }
        node.textContent = s === undefined ? "" : s;
      };
    }
    set(item.value);
    return {
      node: node,
      set: set,
      lock: function (on) { locked = !!on; if (input) input.disabled = locked; },
      idle: function () { return !locked && (!input || document.activeElement !== input); }
    };
  }

  function confRow(item) {
    var cur = item;                          // 后台最近一次给的这一项
    var err = el("div", { cls: "x-set-err", hidden: true });
    var src = el("span");
    var back = el("button", { cls: "x-link", type: "button", text: "恢复默认" });
    var ctl = makeControl(item, save, bad);
    var node = el("div", { cls: "x-set-row" }, [
      el("div", { cls: "x-set-main" }, [
        el("div", { cls: "x-set-lbl", text: item.label || item.key }),
        item.help ? el("div", { cls: "x-set-help", text: item.help }) : null,
        el("div", { cls: "x-set-src" }, [src, back]),
        err
      ]),
      el("div", { cls: "x-set-ctl" }, ctl.node)
    ]);

    function showErr(msg) {
      err.textContent = msg || "";
      err.hidden = !msg;
    }

    function meta() {
      src.textContent = "来自：" + String(cur.source_name || cur.source || "—") + (cur.floor ? "　安全底线，只能设得更严" : "");
      back.hidden = !cur.source || cur.source === "default";       // 已经是内置默认就不用恢复
    }

    function bad(msg) {
      ctl.set(cur.value);
      showErr(msg);
    }

    function save(value) {
      showErr("");
      ctl.lock(true);
      X.api("/api/x/conf", { scope: "personal", key: cur.key, value: value }).then(function (r) {
        ctl.lock(false);
        if (r && r.ok === true) {
          cur.value = value;
          if (S.run) S.run.sync();
          loadConf(true);                    // 把「来自」更新过来
        } else {
          bad(String((r && r.msg) || "没有保存上"));       // 控件恢复成原值，原因显示在这一项下面
        }
      });
    }

    back.onclick = function () {
      showErr("");
      back.disabled = true;
      X.api("/api/x/conf", { scope: "personal", key: cur.key, reset: true }).then(function (r) {
        back.disabled = false;
        if (!r || r.ok !== true) {
          showErr(String((r && r.msg) || "没有恢复上"));
          return;
        }
        loadConf(true).then(function () {
          if (cur.source && cur.source !== "default") {
            X.toast("已去掉个人这一层的设置，现在的值来自：" + String(cur.source_name || cur.source));
          } else {
            X.toast("已恢复默认");
          }
        });
      });
    };

    meta();
    return {
      node: node,
      update: function (fresh) {
        cur = fresh;
        meta();
        if (ctl.idle()) ctl.set(fresh.value);          // 正在改的那一项不去动它
      }
    };
  }

  // 「现在采一次」返回的各来源条数，写成一句话
  function runText(r) {
    var parts = [];
    function walk(obj, depth) {
      Object.keys(obj).forEach(function (k) {
        var v = obj[k];
        var it = confItem("observe." + k);
        var label = (it && it.label) || k;
        if (num(v)) parts.push(label + " " + v + " 条");
        else if (typeof v === "string" && v) parts.push(label + "：" + v);
        else if (v && typeof v === "object" && !Array.isArray(v) && depth < 1) walk(v, depth + 1);
      });
    }
    var res = r.result;
    if (res && typeof res === "object" && !Array.isArray(res)) walk(res, 0);
    else if (num(res)) parts.push("新记了 " + res + " 条");
    else if (typeof res === "string" && res) parts.push(res);
    return parts.length ? "采完了：" + parts.join(" · ") : String(r.msg || "采完了，没有新的");
  }

  function runRow() {
    var out = el("div", { cls: "x-set-help" });
    var btn = el("button", { cls: "btn sm", type: "button", text: "现在采一次" });
    var running = false, hinted = false;

    function say(text, isErr) {
      out.className = isErr ? "x-set-err" : "x-set-help";
      out.textContent = text;
    }

    function sync() {
      var on = observeOn();
      btn.disabled = running || on === false;
      if (running) return;
      if (on === false) {
        var sw = confItem(OBSERVE_SWITCH);
        say("总开关关着，先打开上面的「" + String((sw && sw.label) || "总开关") + "」再采。", false);
        hinted = true;
      } else if (hinted) {
        say("", false);
        hinted = false;
      }
    }

    btn.onclick = function () {
      if (running || observeOn() === false) return;
      running = true;
      hinted = false;
      sync();
      say("正在采…", false);
      X.api("/api/x/observe/run", {}).then(function (r) {
        running = false;
        if (r && r.ok === true) {
          say(runText(r), false);
          sync();
          load();                            // 采到了新的，数字可能变
        } else {
          say(String((r && r.msg) || "没有采成"), true);
          btn.disabled = observeOn() === false;
        }
      });
    };

    S.run = { sync: sync };
    return el("div", { cls: "x-set-row x-last" }, [
      el("div", { cls: "x-set-main" }, [
        el("div", { cls: "x-set-lbl", text: "手动采一次" }),
        el("div", { cls: "x-set-help", text: "不等下一次定时，现在就采一遍。" }),
        out
      ]),
      el("div", { cls: "x-set-ctl" }, btn)
    ]);
  }

  // ---------- 放弃 / 停止之后问一句原因 ----------
  // 面板的放弃、停止函数成功失败都不返回结果，所以不看返回值，看事实：
  // 操作做完以后，面板数据里这个任务变成了「已放弃」或「已取消」，而且结束时间就在刚才，才问。
  var ask = { box: null, timer: 0 };
  var watching = [];                         // [{id, at}]：刚点过放弃 / 停止、还在等结果的任务

  function closeAsk() {
    if (ask.timer) clearTimeout(ask.timer);
    ask.timer = 0;
    if (ask.box && ask.box.parentNode) ask.box.parentNode.removeChild(ask.box);
    ask.box = null;
  }

  // task: {id, title, need}；need 是 "outcome"（放弃了，问结果分类）或 "reason"（停止了，问取消原因）
  function openAsk(task) {
    closeAsk();                              // 同时只显示一个，新的替换旧的
    var pick = choicesFor(task.need);
    var err = el("div", { cls: "x-ask-err", hidden: true });
    var life = el("div", { cls: "x-ask-life" });
    var btns = pick.codes.map(function (code) {
      var b = el("button", { cls: "btn sm", type: "button", text: nm(pick.group, code) });
      b.onclick = function () { choose(code); };
      return b;
    });
    var later = el("button", { cls: "btn sm ghost", type: "button", text: "以后再说" });
    var box = el("div", { cls: "x-ask", role: "status" }, [
      el("div", { cls: "x-ask-q", text: task.need === "reason" ? "这次停止是因为？" : "这次放弃是因为？" }),
      task.title ? el("div", { cls: "x-ask-what", text: task.title, title: task.title }) : null,
      el("div", { cls: "x-ask-btns" }, btns.concat([later])),
      err,
      life
    ]);

    function mine() { return ask.box === box; }

    function arm() {                         // 开始（或重新开始）20 秒倒计时
      if (ask.timer) clearTimeout(ask.timer);
      life.className = "x-ask-life";
      life.style.animationDuration = ASK_MS + "ms";
      ask.timer = setTimeout(function () { if (mine()) closeAsk(); }, ASK_MS);
    }

    function lock(on) {
      btns.forEach(function (b) { b.disabled = on; });
    }

    function choose(code) {
      var body = { task: task.id };
      body[task.need] = code;
      lock(true);
      if (mine() && ask.timer) { clearTimeout(ask.timer); ask.timer = 0; }     // 等后台回话的时候不倒计时
      life.className = "x-ask-life x-paused";
      classify(body).then(function (r) {
        if (r && r.ok === true) {
          X.toast("已记为「" + nm(pick.group, code) + "」");
          if (mine()) closeAsk();
          load();
        } else if (mine()) {
          err.textContent = String((r && r.msg) || "没有记上") + "（也可以稍后到成效页的待分类里补选）";
          err.hidden = false;
          lock(false);
          arm();
        } else {
          X.toast(String((r && r.msg) || "没有记上，可以到成效页的待分类里补选"), "err");
        }
      });
    }

    later.onclick = function () { if (mine()) closeAsk(); };
    document.body.appendChild(box);
    ask.box = box;
    arm();
  }

  function findTask(data, id) {
    var list = data && data.auto && Array.isArray(data.auto.tasks) ? data.auto.tasks : [];
    for (var i = 0; i < list.length; i++) if (list[i] && String(list[i].id) === id) return list[i];
    return null;
  }

  // 任务的结束时间形如「12-24 20:15:03」（没有年份）。看不懂就不拿它卡。
  function closedAround(closed, at) {
    var m = /^(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?/.exec(String(closed || ""));
    if (!m) return true;
    var d = new Date(new Date(at).getFullYear(), Number(m[1]) - 1, Number(m[2]), Number(m[3]), Number(m[4]), Number(m[5] || 0));
    if (d.getTime() - at > 86400000) d.setFullYear(d.getFullYear() - 1);              // 跨年
    else if (at - d.getTime() > 300 * 86400000) d.setFullYear(d.getFullYear() + 1);
    return Math.abs(at - d.getTime()) <= CLOSED_WINDOW_MS;
  }

  function haveNames(need) {
    var g = S.names && S.names[need === "reason" ? "reasons" : "outcomes"];
    return !!g && typeof g === "object" && Object.keys(g).length > 0;
  }

  function checkWatching(data) {
    if (!watching.length) return;
    var now = Date.now();
    var keep = [], hit = null;
    watching.forEach(function (w) {
      if (now - w.at > WATCH_MS) return;                 // 等太久了，不问了（成效页的待分类里还能补选）
      var t = findTask(data, w.id);
      // 放弃一个正在执行的任务，后台走的是停止，任务变成「已取消」：这时问的是取消原因
      var need = !t ? "" : (t.status === "rejected" ? "outcome" : (t.status === "cancelled" ? "reason" : ""));
      if (!need) { keep.push(w); return; }
      if (closedAround(t.closed, w.at)) hit = { id: w.id, title: String(t.title || ""), need: need };
    });
    watching = keep;
    if (!hit) return;
    if (haveNames(hit.need)) { openAsk(hit); return; }
    load().then(function () {                            // 中文名还没拿到：先取一次
      if (haveNames(hit.need)) openAsk(hit);
      else note("拿不到分类的名字，这次不问了");
    });
  }

  // 包在面板的放弃 / 停止函数后面：第一个参数是任务号
  function afterEnd(args) {
    var id = args && args[0];
    if (typeof id !== "string" && typeof id !== "number") return;
    id = String(id);
    if (!id) return;
    watching = watching.filter(function (w) { return w.id !== id; });
    watching.push({ id: id, at: Date.now() });
    checkWatching(X.data());
  }

  // ---------- 登记 ----------
  X.stats = {
    reload: load,
    week: { labelOf: labelOf, mondayOf: mondayOf, shiftWeek: shiftWeek }
  };

  X.view("stats", "成效", "◔", render, {
    badge: function () { return S.pending > 0 ? S.pending : ""; }
  });

  if (!X.wrap(REJECT_FN, afterEnd)) note("没找到面板的放弃函数 " + REJECT_FN + "，放弃时不会问原因（成效页的待分类里可以补选）");
  if (!X.wrap(CANCEL_FN, afterEnd)) note("没找到面板的停止函数 " + CANCEL_FN + "，停止时不会问原因（成效页的待分类里可以补选）");

  X.onData(function (data) {
    checkWatching(data);
    // 成效页没开着的时候，隔一阵为角标取一次；开着的时候由 render 负责
    if (!isVisible() && !S.loading && Date.now() - S.loadedAt > BADGE_MS) load();
  });

  load();
})();
