/* 生成的页面：对话里扫描以后保留下来的页面，每个在左侧是一个标签。默认只能看；
 * 打开「允许触发」以后，登记过的任务旁边有触发按钮。
 *
 * 触发不直接调来源：点按钮只是让后台用一个标准操作建一条运行记录，停在预览；确认、执行、重做、终止
 * 都走指令已有的接口（/api/x/command/…），卡片也用指令页的那一种画法。没有一个按钮是点了就直接触发的。
 *
 * 只用页面自己的接口（/api/x/pages/…）和上面说的指令接口。页面上画什么由后台存的声明决定：块的种类、列的种类是固定的几种，
 * 这里只认这几种，别的不画。对象的状态每次打开页面时取一次，后台不轮询。
 * 所有文字进 textContent。链接只经 CSMX.extlink 建：地址必须在后台给出的来源地址之下，否则只显示文字。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.pages) return;
  var el = X.el;

  var STATE = { success: "成功", failure: "失败", unstable: "不稳定", aborted: "已中止", running: "进行中", never: "还没有构建过" };
  var COLS = { name: "名字", state: "状态", when: "时间", link: "链接", path: "位置" };
  var RUN_POLL_MS = 3000;
  var RUN_OVER = { done: 1, cancelled: 1 };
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
      fetchActs(id);
      return fetchState(id, false);
    });
  }

  // ---------- 触发：能不能、表单、运行 ----------
  function fetchActs(id) {
    var S = P[id];
    return X.api("/api/x/pages/actions?id=" + encodeURIComponent(id)).then(function (r) {
      if (!r || !r.ok) return;
      S.acts = r;
      S.runs = S.runs || {};
      S.forms = S.forms || {};
      Object.keys(r.objects || {}).forEach(function (oid) {       // 打开页面时还没结束的运行：直接显示出来
        var run = r.objects[oid].run;
        if (run && !S.runs[oid]) S.runs[oid] = run;
      });
      softDraw(id);
      pollRuns(id);
    });
  }

  // 正在表单里打字的时候不重画（会丢掉焦点），等下一次
  function softDraw(id) {
    var S = P[id];
    var a = document.activeElement;
    if (S && S.root && a && S.root.contains(a) && (a.tagName === "INPUT" || a.tagName === "TEXTAREA")) { S.stale = true; return; }
    draw(id);
  }

  function allow(id, on) {
    var S = P[id];
    post("allow", { id: id, on: on }).then(function (r) {
      if (!r || !r.ok) { X.toast((r && r.msg) || "没有成功", "err"); return; }
      take(S, r);
      fetchActs(id);
      refill(id);
    });
  }

  // 改了页面以后，后台给回来的「助手写的那一块」里没有状态。有这一块的话再取一次状态（有缓存，不会多问来源）
  function refill(id) {
    var S = P[id];
    if (S && S.custom && S.custom.doc && S.connect) fetchState(id, false);
  }

  function register(id, o, kind) {
    post("register", { id: id, object: o.id, kind: kind || "" }).then(function (r) {
      X.toast((r && r.msg) || (r && r.ok ? "已登记" : "没有登记上"), r && r.ok ? "" : "err");
      fetchActs(id);
    });
  }

  function startRun(id, o, params) {
    var S = P[id];
    post("run", { id: id, object: o.id, params: params || null }).then(function (r) {
      if (!r || !r.ok || !r.run) { X.toast((r && r.msg) || "没有开始", "err"); return fetchActs(id); }
      S.runs[o.id] = r.run;
      delete S.forms[o.id];
      draw(id);
      fetchActs(id);            // 这个对象现在有一次没结束的运行：按钮要收起来
    });
  }

  function actRun(id, oid, action) {
    var S = P[id];
    var run = S.runs[oid];
    if (!run) return;
    X.api("/api/x/command/" + action, { id: run.id }).then(function (r) {
      if (r && r.run) S.runs[oid] = r.run;
      if (!r || !r.ok) X.toast((r && r.msg) || "没有成功", "err");
      draw(id);
      pollRuns(id);
    });
  }

  function pollRuns(id) {
    var S = P[id];
    if (!S) return;
    clearTimeout(S.runTimer);
    var live = Object.keys(S.runs || {}).filter(function (oid) { return X.command && X.command.live && X.command.live[S.runs[oid].status]; });
    if (!live.length || !S.root || !S.root.isConnected) return;
    S.runTimer = setTimeout(function () {
      Promise.all(live.map(function (oid) {
        return X.api("/api/x/command/run?id=" + encodeURIComponent(S.runs[oid].id)).then(function (r) {
          if (!r || !r.ok || !r.run || !S.runs[oid]) return false;
          S.runs[oid] = r.run;
          return !!RUN_OVER[r.run.status];
        });
      })).then(function (over) {
        softDraw(id);
        if (over.some(function (x) { return x; })) { fetchState(id, true); fetchActs(id); }   // 有一次跑完了：看看最新的构建结果
        else pollRuns(id);
      });
    }, RUN_POLL_MS);
  }

  // 助手写的界面放在不给任何权限的沙箱框里：里面的脚本不运行，够不到面板，框里的文档自带「不许联网」的策略。
  // 另外给面板自己加一条策略：框里只能是面板自己的内容。这样框里的东西即使被人点了，也去不了外面的地址。
  // 这条策略加上以后对整个面板生效，直到刷新；面板自己的框（周报）指向的是本站，不受影响。
  var framePolicy = false;
  function guardFrames() {
    if (framePolicy) return;
    framePolicy = true;
    document.head.appendChild(el("meta", { "http-equiv": "Content-Security-Policy", content: "frame-src 'self'" }));
  }

  function dropCustom(id) {
    post("custom_drop", { id: id }).then(function (r) {
      var S = P[id];
      if (!S) return;
      if (r && r.ok) { take(S, r); S.note = "已拿掉助手写的那一块"; }
      else S.note = "没有拿掉：" + ((r && r.msg) || "原因不明");
      draw(id);
    });
  }

  // ---------- 助手写的界面里的交互：框和面板之间说的话 ----------
  // 框里跑的是面板自己的一段脚本，但这里仍然不信框说的任何话：每条消息都重新查。
  // 沙箱框的来源地址是空的，所以认的是「消息是不是从这个页面现在的那个框来的」，不看来源地址。
  var KIT_MARK = "csm-pagekit", KIT_TYPES = { ready: 1, height: 1, run: 1, ui: 1 };
  var KIT_HEIGHT = [120, 900], KIT_UI_MAX = 2000, KIT_RUN_GAP_MS = 1000;
  var kitFrames = [];                 // 现在页面上的交互框：{frame, id, S}
  var kitListening = false;

  function kitWatch(frame, id, S) {
    kitFrames = kitFrames.filter(function (k) { return k.frame.isConnected; });
    kitFrames.push({ frame: frame, id: id, S: S });
    if (kitListening) return;
    kitListening = true;
    window.addEventListener("message", kitMessage);
  }

  function kitRunnable(S) {
    if (S.readonly || !S.acts || !S.acts.allowed) return [];      // 预览里、没有允许触发的页面上，一个都不给
    return visible(S).filter(function (o) { var info = (S.acts.objects || {})[o.id]; return !!(info && info.can); })
      .map(function (o) { return o.id; });
  }

  function kitMessage(e) {
    var d = e.data, k = null;
    kitFrames.forEach(function (x) { if (x.frame.isConnected && x.frame.contentWindow === e.source) k = x; });
    if (!k || !d || typeof d !== "object" || Array.isArray(d) || d.x !== KIT_MARK) return;
    if (typeof d.type !== "string" || !Object.prototype.hasOwnProperty.call(KIT_TYPES, d.type)) return;
    var S = k.S;
    if (d.type === "ready") {
      k.frame.contentWindow.postMessage({ x: KIT_MARK, type: "init", runnable: kitRunnable(S), ui: S.kitUi || null }, "*");
    } else if (d.type === "height") {
      if (typeof d.h === "number" && isFinite(d.h)) {
        S.kitH = Math.max(KIT_HEIGHT[0], Math.min(KIT_HEIGHT[1], Math.round(d.h)));   // 记着，页面重画时框不会先缩回去
        k.frame.style.height = S.kitH + "px";
      }
    } else if (d.type === "ui") {       // 选了哪个筛选之类：代存着，框重新加载以后递回去。只在这次打开页面期间有效
      var text = "";
      try { text = JSON.stringify(d.ui); } catch (err) { return; }
      if (d.ui && typeof d.ui === "object" && text && text.length <= KIT_UI_MAX) S.kitUi = JSON.parse(text);
    } else if (d.type === "run") {
      kitRun(k.id, S, d.id);
    }
  }

  // 框里点了「触发」：做的事和使用者点清单里那一行的「触发」完全一样，预览、表单、确认都在清单那边
  function kitRun(id, S, oid) {
    if (S.readonly || typeof oid !== "string" || !S.acts || !S.acts.allowed) return;
    var now = Date.now();
    if (S.kitRunAt && now - S.kitRunAt < KIT_RUN_GAP_MS) return;
    var o = null;
    (S.decl.objects || []).forEach(function (x) { if (x.id === oid && !x.hidden) o = x; });
    var info = o && (S.acts.objects || {})[oid];
    if (!info || !info.can) return;
    S.kitRunAt = now;
    if (visible(S).indexOf(o) < 0) { X.toast("这个对象现在不在上面的清单里（顶栏选了别的项目），切回来再触发", "err"); return; }
    trigger(id, S, o, true);
    var row = S.rows && S.rows[oid];
    if (row && row.scrollIntoView) row.scrollIntoView({ block: "center" });
  }

  function drawCustom(id, S) {
    var c = S.custom;
    if (!c) return null;
    var drop = S.readonly ? null : el("button", { cls: "x-link", type: "button", text: "拿掉这一块", onclick: function () { dropCustom(id); } });
    if (c.off) {
      return el("div", { cls: "x-pg-dim" }, [
        el("span", { text: "这里有一块助手写的界面，现在没有开启，所以不显示。到档案页打开「生成的页面：助手写的界面」就能看到。" }), drop]);
    }
    if (c.bad) {
      return el("div", { cls: "x-pg-dim" }, [
        el("span", { text: "这里有一块助手写的界面不合规，没有显示。可以让助手重写，或者拿掉。" }), drop]);
    }
    guardFrames();
    var kit = c.mode === "kit";
    var ink = getComputedStyle(document.body).color || "";
    var doc = String(c.doc || "");
    if (c.mark && /^rgba?\([\d., ]+\)$/.test(ink)) doc = doc.replace(c.mark, "<style>body{color:" + ink + "}</style>");
    var frame = document.createElement("iframe");
    frame.className = "x-pg-frame";
    // 不用交互时框不给任何权限；用交互时只给「运行脚本」，脚本是面板自己的那一段，文档里的策略只认它
    frame.setAttribute("sandbox", kit ? "allow-scripts" : "");
    frame.setAttribute("referrerpolicy", "no-referrer");
    frame.setAttribute("title", "助手写的界面");
    frame.style.height = ((kit && S.kitH) || c.height || 320) + "px";
    frame.srcdoc = doc;
    if (kit) kitWatch(frame, id, S);
    var say = kit ? "以下是助手写的界面 · 里面的筛选和按钮是面板提供的"
      : c.kit_off ? "以下是助手写的界面 · 里面的交互没有开启，现在只能看"
        : "以下是助手写的界面 · 只能看，里面没有能点的东西";
    return el("div", { cls: "x-pg-custom" }, [
      el("div", { cls: "x-pg-custom-tag" }, [el("span", { text: say }), drop]),
      frame,
      el("div", { cls: "x-pg-custom-tag", text: "以上是助手写的界面" })
    ]);
  }

  function take(S, r) {
    S.err = "";
    S.custom = r.custom || null;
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
      if (r && r.ok) { S.states = r.states || {}; S.ts = r.ts || 0; S.stateNote = ""; if (r.custom) S.custom = r.custom; }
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
      fetchActs(id);
      refill(id);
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
      fetchActs(id);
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
    var top = S.readonly ? "" : (typeof X.project === "function" ? X.project() : "");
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
    if (S.readonly) {                     // 预览：没有会改东西的按钮。状态要点了才向来源取
      var kids0 = [el("span", { cls: "x-pg-title", text: d.title }), el("span", { cls: "x-pg-dim", text: "预览：保留以后就是这个样子" })];
      if (typeof S.onState === "function" && !S.got) {
        kids0.push(el("button", { cls: "btn sm ghost", type: "button", text: "取状态", title: "向来源读一次这些任务最近的构建结果", onclick: S.onState }));
      }
      return el("div", { cls: "x-pg-head" }, kids0);
    }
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
    if (S.acts) {
      var on = !!S.acts.allowed;
      var sw = btn("允许触发：" + (on ? "开" : "关"), function () { allow(id, !on); }, on ? "btn sm" : "btn sm ghost");
      sw.title = S.acts.command ? "开着时，登记过的任务旁边有触发按钮。点了先出预览，确认以后才执行" : "指令没有开启，页面上不能触发";
      if (!S.acts.command && !on) sw.disabled = true;
      kids.push(sw);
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
    if (col === "state") return el("span", { cls: st.cls, text: st.text, title: st.text });
    if (col === "when") return el("span", { cls: "x-pg-dim", text: st.when || "" });
    if (col === "path") return el("span", { cls: "x-pg-dim", text: o.path || "顶层" });
    if (col === "link") {
      var a = X.extlink("打开", o.url, S.origin);
      a.className = "x-pg-link";
      return a;
    }
    return null;
  }

  // 这一行能做什么：触发、登记，或者写明为什么不能
  // 点「触发」：有参数表单的展开表单，没有的直接建一条停在预览的运行记录。
  // keepOpen 是助手写的界面里的按钮用的：表单已经开着就留着，不来回开关
  function trigger(id, S, o, keepOpen) {
    var info = ((S.acts || {}).objects || {})[o.id];
    if (!info || !info.can) return;
    if (info.form && info.form.length) {
      S.forms = S.forms || {};
      if (S.forms[o.id] && !keepOpen) S.forms[o.id] = null;
      else S.forms[o.id] = S.forms[o.id] || { values: {} };
      draw(id);
    } else startRun(id, o, null);
  }

  function actCell(id, S, o) {
    var info = ((S.acts || {}).objects || {})[o.id];
    if (!info) return el("div", { cls: "x-pg-c x-pg-c-act" });
    var kids = [];
    if (info.can) {
      var go = el("button", { cls: "btn sm", type: "button", text: "触发" + (info.confirm ? " ⚠" : ""),
        onclick: function () { trigger(id, S, o, false); } });
      go.title = "档案里的叫法：" + info.job + "（" + info.kind + "）。" + (info.confirm ? "发布、提审类的构建每次都要确认。" : "") + "点了先出预览";
      kids.push(go);
    } else if (info.register) {
      var kind = el("select", { cls: "select x-pg-kind", title: "这个任务的性质。不填的按发布类对待，每次触发都要确认" },
        [el("option", { value: "", text: "性质不填" })].concat(Object.keys(S.acts.kinds || {}).map(function (k) {
          return el("option", { value: k, text: S.acts.kinds[k] });
        })));
      kids.push(kind);
      kids.push(el("button", { cls: "btn sm ghost", type: "button", text: "登记", title: "登记到「" + (o.project || "") + "」的档案，登记以后才能触发",
        onclick: function () { register(id, o, kind.value); } }));
    } else if (!S.runs[o.id]) {
      kids.push(el("span", { cls: "x-pg-dim x-pg-why", title: info.why, text: info.why }));
    }
    return el("div", { cls: "x-pg-c x-pg-c-act" }, kids);
  }

  // 触发前选参数的表单。初值是档案里的默认值；只把改过的交上去
  function formPanel(id, S, o) {
    var info = S.acts.objects[o.id];
    var st = S.forms[o.id];
    var rows = info.form.map(function (f) {
      var has = Object.prototype.hasOwnProperty.call(st.values, f.name);
      var cur = has ? st.values[f.name] : f["default"];
      var ctl;
      if (f.type === "bool") {
        ctl = el("input", { type: "checkbox" });
        ctl.checked = cur === true;
        ctl.addEventListener("change", function () { st.values[f.name] = ctl.checked; });
      } else if (f.type === "choice") {
        ctl = el("select", { cls: "select x-pg-fctl" }, f.choices.map(function (c) { return el("option", { value: c, text: c }); }));
        ctl.value = String(cur);
        ctl.addEventListener("change", function () { st.values[f.name] = ctl.value; });
      } else {
        ctl = el("input", { cls: "input x-pg-fctl", type: "text", maxlength: "500", spellcheck: "false" });
        ctl.value = cur === null || cur === undefined ? "" : String(cur);
        ctl.addEventListener("input", function () { st.values[f.name] = ctl.value; });
      }
      return el("label", { cls: "x-pg-frow" }, [el("span", { cls: "x-pg-flbl", text: f.name }), ctl]);
    });
    return el("div", { cls: "x-pg-panel" }, [el("div", { cls: "x-pg-dim", text: "触发「" + info.job + "」前可以改参数。没改的用档案里的默认值" })]
      .concat(rows).concat([el("div", { cls: "x-pg-row" }, [
        el("button", { cls: "btn sm", type: "button", text: "看预览", onclick: function () { startRun(id, o, st.values); } }),
        el("button", { cls: "btn sm ghost", type: "button", text: "取消", onclick: function () { delete S.forms[o.id]; draw(id); } })
      ])]));
  }

  function runPanel(id, S, o) {
    var run = S.runs[o.id];
    var kids = [X.command.card(run, function (a) { actRun(id, o.id, a); })];
    if (RUN_OVER[run.status]) {
      kids.push(el("button", { cls: "x-link", type: "button", text: "收起", onclick: function () { delete S.runs[o.id]; draw(id); fetchActs(id); } }));
    }
    return el("div", { cls: "x-pg-panel" }, kids);
  }

  function drawRow(id, S, o, cols) {
    if (S.readonly) {
      return [el("div", { cls: "x-pg-line" }, cols.map(function (c) {
        return el("div", { cls: "x-pg-c x-pg-c-" + c }, [cell(S, o, c)]);
      }).concat([el("div", { cls: "x-pg-c x-pg-c-tail" }, [el("span", { cls: "x-pg-dim", text: o.project || "全局" })])]))];
    }
    var sel = el("select", { cls: "select x-pg-proj", title: "这个对象属于哪个项目", onchange: function () { change(id, { object: o.id, project: sel.value }); } },
      [el("option", { value: "", text: "全局" })].concat((S.projects || []).map(function (p) { return el("option", { value: p, text: p }); })));
    sel.value = o.project || "";
    var tail = [sel];
    if (o.gone) tail.push(el("button", { cls: "x-link", type: "button", text: "删掉", onclick: function () { change(id, { object: o.id, remove: true }, "已从页面里删掉"); } }));
    else tail.push(el("button", { cls: "x-link", type: "button", text: "隐藏", onclick: function () { change(id, { object: o.id, hidden: true }); } }));
    var allowed = !!(S.acts && S.acts.allowed);
    var line = el("div", { cls: "x-pg-line" + (o.gone ? " x-pg-gone" : "") }, cols.map(function (c) {
      return el("div", { cls: "x-pg-c x-pg-c-" + c }, [cell(S, o, c)]);
    }).concat(allowed ? [actCell(id, S, o)] : []).concat([el("div", { cls: "x-pg-c x-pg-c-tail" }, tail)]));
    if (S.rows) S.rows[o.id] = line;
    var out = [line];
    if (allowed && S.forms && S.forms[o.id] && S.acts.objects[o.id] && S.acts.objects[o.id].can) out.push(formPanel(id, S, o));
    if (S.runs && S.runs[o.id] && X.command && typeof X.command.card === "function") out.push(runPanel(id, S, o));
    return out;
  }

  function drawObjects(id, S, block) {
    var cols = (block.columns || []).filter(function (c) { return COLS[c]; });
    var objs = visible(S);
    var allowed = !!(S.acts && S.acts.allowed);
    var out = [el("div", { cls: "x-pg-line x-pg-th" }, cols.map(function (c) { return el("div", { cls: "x-pg-c x-pg-c-" + c, text: COLS[c] }); })
      .concat(allowed ? [el("div", { cls: "x-pg-c x-pg-c-act", text: "触发" })] : [])
      .concat([el("div", { cls: "x-pg-c x-pg-c-tail", text: "所属项目" })]))];
    if (!objs.length) out.push(el("div", { cls: "x-pg-dim x-pg-empty", text: "这里没有对象。" + (X.project && X.project() ? "顶栏选了项目，只显示这个项目的。" : "") }));
    if (block.group_by === "none") {
      objs.forEach(function (o) { drawRow(id, S, o, cols).forEach(function (n) { out.push(n); }); });
    } else {
      var groups = {};
      objs.forEach(function (o) { (groups[o.project || ""] = groups[o.project || ""] || []).push(o); });
      Object.keys(groups).sort(function (a, b) { return a === "" ? 1 : b === "" ? -1 : a < b ? -1 : 1; }).forEach(function (g) {     // 全局排最后
        out.push(el("div", { cls: "x-pg-group", text: (g || "全局") + "　" + groups[g].length + " 个" }));
        groups[g].forEach(function (o) { drawRow(id, S, o, cols).forEach(function (n) { out.push(n); }); });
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
    paint(id, S);
  }

  // 按一份声明把页面画进 S.root。正式的页面和对话页里的预览用的是同一段
  function paint(id, S) {
    S.root.textContent = "";
    if (!S.decl) { S.root.appendChild(el("div", { cls: "x-pg-dim", text: S.err || "正在读取…" })); return; }
    S.proj = typeof X.project === "function" ? X.project() : "";
    S.stale = false;
    S.rows = {};
    S.root.appendChild(drawHead(id, S));
    if (S.acts && S.acts.allowed && !S.acts.command) {
      S.root.appendChild(el("div", { cls: "x-pg-warn", text: "指令没有开启，页面上不能触发。到档案页打开「指令」以后才有触发按钮。" }));
    }
    if (S.fb) S.root.appendChild(drawFeedback(id, S));
    if (S.note) S.root.appendChild(el("div", { cls: "x-pg-dim", text: S.note }));
    if (S.stateNote) S.root.appendChild(el("div", { cls: "x-pg-warn", text: S.stateNote }));
    (S.decl.blocks || []).forEach(function (b) {
      if (b.type === "summary") S.root.appendChild(drawSummary(S));
      else if (b.type === "objects") S.root.appendChild(drawObjects(id, S, b));
      else if (b.type === "note") S.root.appendChild(el("div", { cls: "x-pg-notetext", text: b.text || "" }));
      else if (b.type === "custom") { var cu = drawCustom(id, S); if (cu) S.root.appendChild(cu); }
      else if (b.type === "links") {
        S.root.appendChild(el("div", { cls: "x-pg-links" }, (b.items || []).map(function (it) { return X.extlink(it.text, it.url, S.origin); })));
      }
    });
    var hid = S.readonly ? null : drawHidden(id, S);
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
    if (S.decl && (top !== S.proj || S.stale)) softDraw(id);
  }

  // 给对话页用：按一份还没保存的声明画出只读的样子。payload 是后台预览接口给的那一份
  function preview(box, payload, onState) {
    paint("preview", { root: box, decl: payload.page, origin: payload.origin || "", projects: payload.projects || [],
      states: payload.states || {}, got: !!payload.states, readonly: true, onState: onState, custom: payload.custom || null });
  }

  X.pages = { reload: reload, preview: preview };
  reload();
})();
