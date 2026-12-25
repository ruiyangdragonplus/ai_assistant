/* 对话页：打字问情况，助手用只读的工具看数据后回答；要动手的事出一张卡片，点了卡片上的按钮才执行。
 *
 * 只用对话自己的接口（/api/x/chat/…）。页面不写任何具体的工具、项目和设置：都由接口给。
 * 卡片上的标题和各行是后台按参数写的，不是模型的话；模型的话画在卡片外面。确认只有点按钮这一种。
 * 后台返回的文字一律进 textContent，不当成网页内容。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.chat) return;
  var el = X.el;

  var POLL_MS = 1500;
  var S = { root: null, top: null, log: null, foot: null, box: null, go: null, meter: null,
    enabled: null, projects: [], sel: null, chats: [], chat: null, limits: {}, modelReady: true, writing: false,
    models: [], model: "", note: "", sig: "", seq: 0, timer: 0, opened: {}, edits: {}, paged: {} };

  var CARD_STATE = { running: "正在执行…", done: "✓ 已经执行", failed: "✗ 没有成功", declined: "没有做", stale: "没有执行，情况变了" };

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
      S.writing = r.writing === true;
      S.models = r.models || [];
      if (!S.chat && !S.modelTouched) S.model = r.model_default || "";      // 新对话：下拉的初值是设置里的默认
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
      if (r && r.ok && r.chat) { S.chat = r.chat; S.limits = r.chat.limits || S.limits; S.writing = r.chat.writing === true; }
      else if (r && r.msg) { S.note = r.msg; S.chat.state = "idle"; }
      draw();
    });
  }

  // 点卡片上的按钮：do 执行、skip 不做、help 辅助按钮。可以改的那一项带着框里现在的内容一起交上去
  function press(card, act) {
    if (busy()) return;
    var input = null;
    var key = S.chat.id + "/" + card.id;
    var has = function (k) { return Object.prototype.hasOwnProperty.call(S.edits, k); };
    if (card.edit) {
      input = {};
      input[card.edit.name] = has(key) ? S.edits[key] : (card.edit.value || "");
    }
    if (card.fields && card.fields.length) {            // 一组可以改的项：框里现在是什么就交什么
      input = input || {};
      input.fields = {};
      card.fields.forEach(function (f) { input.fields[f.name] = has(key + "#" + f.name) ? S.edits[key + "#" + f.name] : f.value; });
    }
    var id = S.chat.id;
    X.api("/api/x/chat/card", { id: id, card: card.id, act: act, input: input }).then(function (r) {
      if (!S.chat || S.chat.id !== id) return;
      if (r && r.enabled === false) { S.enabled = false; return draw(); }
      if (r && r.chat) { S.chat = r.chat; S.writing = r.chat.writing === true; }
      S.note = (!r || !r.ok) ? ((r && r.msg) || "没有成功") : "";
      if (r && r.ok) {                                   // 后台收下了：以后以后台存的为准
        delete S.edits[key];
        (card.fields || []).forEach(function (f) { delete S.edits[key + "#" + f.name]; });
      }
      S.sig = "";
      draw();
      poll();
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
    X.api("/api/x/chat/send", { id: S.chat ? S.chat.id : "", text: text, project: S.sel || "", model: S.model || "" }).then(function (r) {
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
    if (!id) { S.chat = null; S.modelTouched = false; draw(); load(); if (S.box) S.box.focus(); return; }
    X.api("/api/x/chat/get?id=" + encodeURIComponent(id)).then(function (r) {
      if (r && r.ok && r.chat) {
        S.chat = r.chat;
        S.model = r.chat.model || "";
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
    if (S.models.length) {
      var ms = el("select", { cls: "select", title: "这一次对话用哪个模型。查情况用便宜的就够；要它想清楚再动手时可以换强的",
        onchange: function () { S.model = ms.value; S.modelTouched = true; } },
        [el("option", { value: "", text: "模型：默认" })].concat(S.models.map(function (m) { return el("option", { value: m, text: "模型：" + m }); })));
      ms.value = S.models.indexOf(S.model) >= 0 ? S.model : "";
      S.top.appendChild(ms);
    }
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

  function drawCard(c) {
    var key = S.chat.id + "/" + c.id;
    var pending = c.state === "pending";
    var kids = [el("div", { cls: "x-ch-ctitle", text: c.title })];
    (c.lines || []).forEach(function (line) { kids.push(el("div", { cls: "x-ch-cline", text: line })); });
    if (c.note) kids.push(el("div", { cls: "x-ch-cline x-ch-dim", text: c.note }));
    if (c.edit) {
      var now = Object.prototype.hasOwnProperty.call(S.edits, key) ? S.edits[key] : (c.edit.value || "");
      if (pending) {
        var box = el("textarea", { cls: "input x-ch-cedit", rows: "3", maxlength: String(c.edit.max || 200), spellcheck: "false",
          placeholder: c.edit.label + (c.edit.must ? "（要填了才能点）" : "") });
        box.value = now;
        box.disabled = busy();
        box.addEventListener("input", function () { S.edits[key] = box.value; });
        kids.push(el("div", { cls: "x-ch-dim", text: c.edit.label + "（可以改）" }));
        kids.push(box);
      } else if (now) {
        kids.push(el("div", { cls: "x-ch-cline", text: c.edit.label + "：\n" + now }));
      }
    }
    (c.fields || []).forEach(function (f) {
      var fk = key + "#" + f.name;
      var cur = Object.prototype.hasOwnProperty.call(S.edits, fk) ? S.edits[fk] : f.value;
      if (!pending) {
        kids.push(el("div", { cls: "x-ch-cline", text: f.label + "：" + (cur === true ? "是" : cur === false ? "否" : (cur === "" ? "（没有填）" : String(cur))) }));
        return;
      }
      var ctl;
      if (f.type === "bool") {
        ctl = el("input", { type: "checkbox" });
        ctl.checked = cur === true;
        ctl.addEventListener("change", function () { S.edits[fk] = ctl.checked; });
      } else if (f.type === "choice") {
        var opts = (f.choices || []).map(function (x) { return el("option", { value: x, text: x }); });
        if ((f.choices || []).indexOf(String(cur)) < 0) opts.unshift(el("option", { value: "", text: "请选一个" }));
        ctl = el("select", { cls: "select x-ch-fctl" }, opts);
        ctl.value = (f.choices || []).indexOf(String(cur)) >= 0 ? String(cur) : "";
        ctl.addEventListener("change", function () { S.edits[fk] = ctl.value; });
      } else {
        ctl = el("input", { cls: "input x-ch-fctl", type: "text", maxlength: "500", spellcheck: "false" });
        ctl.value = cur === null || cur === undefined ? "" : String(cur);
        ctl.addEventListener("input", function () { S.edits[fk] = ctl.value; });
      }
      ctl.disabled = busy();
      kids.push(el("label", { cls: "x-ch-frow" }, [el("span", { cls: "x-ch-flbl", text: f.label }), ctl]));
    });
    if (pending) {
      var off = busy() || !S.writing;
      var btns = [
        el("button", { cls: "btn sm", type: "button", text: c.button || "做", disabled: off, onclick: function () { press(c, "do"); } }),
        el("button", { cls: "btn sm ghost", type: "button", text: "不做", disabled: off, onclick: function () { press(c, "skip"); } })
      ];
      if (c.helper && c.edit) btns.push(el("button", { cls: "btn sm ghost", type: "button", text: c.helping ? "正在起草…" : c.helper,
        disabled: off, onclick: function () { press(c, "help"); } }));
      kids.push(el("div", { cls: "x-ch-cbtns" }, btns));
      if (!S.writing) kids.push(el("div", { cls: "x-ch-dim", text: "对话里的动手没有开启，这张卡片现在点不了。" }));
      if (c.msg) kids.push(el("div", { cls: "x-ch-cline x-ch-warn", text: c.msg }));      // 入口让再确认一次、或者起草的备注
    } else {
      kids.push(el("div", { cls: "x-ch-cres x-ch-c-" + c.state, text: (CARD_STATE[c.state] || c.state) + (c.msg ? "：" + c.msg : "") }));
      if (c.tool === "op_run" && (c.state === "done" || c.state === "failed")) {
        kids.push(el("div", { cls: "x-ch-cbtns" }, [el("button", { cls: "btn sm ghost", type: "button", text: "去指令页", onclick: function () { X.show("command"); } })]));
      }
    }
    return el("div", { cls: "x-ch-card x-ch-card-" + c.state }, kids);
  }

  function drawTurn(t, last) {
    var waiting = last && busy() && !(S.chat.turns || []).some(function (x) {
      return (x.cards || []).some(function (c) { return c.state === "running" || c.helping; });
    });
    var kids = [el("div", { cls: "x-ch-user", text: t.user })];
    var ans = [];
    (t.calls || []).forEach(function (c, i) {
      if (c.card && c.ok) return;                       // 出成了的卡片画在下面，这里不重复
      if (c.card) return ans.push(el("div", { cls: "x-ch-dim x-ch-failed", text: (c.label || c.tool) + " · 没有出卡片：" + (c.msg || "原因不明") }));
      ans.push(drawCall(c, S.chat.id + "/" + t.n + "/" + i));
    });
    if (t.say) ans.push(el("div", { cls: "x-ch-say" + (t.kind === "error" ? " x-ch-failed" : ""), text: t.say }));
    (t.cards || []).forEach(function (c) { ans.push(drawCard(c)); });
    if (waiting) ans.push(el("div", { cls: "x-ch-dim", text: (t.calls || []).length ? "查到了一些，正在接着想…" : "正在想…" }));
    if (t.kind === "op" && !(t.cards || []).length) ans.push(el("button", { cls: "btn sm", type: "button", text: "去指令页", onclick: function () { X.show("command"); } }));
    if (t.cannot) ans.push(el("div", { cls: "x-ch-dim", text: "这件事现在在对话里做不到，已经记了一笔。" }));
    var tail = [];
    if (t.cost) tail.push(el("span", { text: "这一句花费 " + money(t.cost) + (t.model ? " · " + t.model : "") }));
    if (!busy() && t.n > 1 && t.n !== (S.chat.since || 1)) {
      tail.push(el("button", { cls: "x-link", type: "button", text: "从这里重新开始", title: "助手以后只看这一句往下的对话。上面的记录还在，只是不再交给它",
        onclick: function () { since(t.n); } }));
    }
    if (tail.length) ans.push(el("div", { cls: "x-ch-dim x-ch-tail" }, tail));
    kids.push(el("div", { cls: "x-ch-ans" }, ans));
    return el("div", { cls: "x-ch-turn" }, kids);
  }

  // 话题的分界：助手只看得到这条线以下的对话
  function since(n) {
    var id = S.chat.id;
    X.api("/api/x/chat/since", { id: id, n: n }).then(function (r) {
      if (!S.chat || S.chat.id !== id) return;
      if (r && r.chat) S.chat = r.chat;
      S.note = (!r || !r.ok) ? ((r && r.msg) || "没有成功") : "";
      draw();
    });
  }

  function sinceLine(text) {
    return el("div", { cls: "x-ch-since" }, [el("span", { text: text })]);
  }

  function drawLog() {
    var atEnd = S.log.scrollHeight - S.log.scrollTop - S.log.clientHeight < 40;
    S.log.textContent = "";
    if (S.note) S.log.appendChild(el("div", { cls: "x-ch-failed x-ch-note", text: S.note }));
    var turns = (S.chat && S.chat.turns) || [];
    if (!turns.length) {
      S.log.appendChild(el("div", { cls: "x-ch-dim x-ch-note", text: "问一句试试，例如：现在有什么要我处理的？有哪些任务出错了？某个设置现在是多少？" }));
      S.log.appendChild(el("div", { cls: "x-ch-dim x-ch-note", text: S.writing
        ? "也可以让它动手：派活、处理任务、改设置等。要动手的事会先出一张卡片，写明要做什么，你点了才执行；打字说好不算。"
        : "现在只能问，不能让它动手：派活、处理任务、改设置还要到各自的页面去做。" }));
    }
    var cut = (S.chat && S.chat.since) || 1;
    turns.forEach(function (t, i) {
      if (t.n === cut && cut > 1) S.log.appendChild(sinceLine("助手只看得到这条线以下的对话"));
      S.log.appendChild(drawTurn(t, i === turns.length - 1));
    });
    if (turns.length && cut > turns.length) S.log.appendChild(sinceLine("下一句起重新开始，助手看不到上面的对话"));
    else if (turns.length > 1 && !busy()) {
      S.log.appendChild(el("button", { cls: "x-link x-ch-fresh", type: "button", text: "下一句重新开始", title: "不想让前面的对话影响下一句时点这里。记录还在",
        onclick: function () { since(turns.length + 1); } }));
    }
    if (atEnd || busy()) S.log.scrollTop = S.log.scrollHeight;
  }

  // 「保留页面」的卡片执行成功以后，让左侧的标签立刻出现
  function syncPages() {
    if (!S.chat || !X.pages || typeof X.pages.reload !== "function") return;
    var fresh = false;
    (S.chat.turns || []).forEach(function (t) {
      (t.cards || []).forEach(function (c) {
        var key = S.chat.id + "/" + c.id;
        if (c.tool === "page_save" && c.state === "done" && !S.paged[key]) { S.paged[key] = 1; fresh = true; }
      });
    });
    if (fresh) X.pages.reload();
  }

  // 预览：最后一张还待确认的「保留页面」卡片保留下来会是什么样。只读，不保存
  function syncPreview() {
    var card = null;
    ((S.chat && S.chat.turns) || []).forEach(function (t) {
      (t.cards || []).forEach(function (c) { if ((c.tool === "page_save" || c.tool === "page_custom") && c.state === "pending") card = c; });
    });
    if (!card || !X.pages || typeof X.pages.preview !== "function") {
      S.side.hidden = true;
      S.side.textContent = "";
      S.pv = null;
      return;
    }
    var key = S.chat.id + "/" + card.id + "/" + card.sig;
    if (S.pv && S.pv.key === key) return;
    S.pv = { key: key };
    loadPreview(card, false);
  }

  function loadPreview(card, withState) {
    var key = S.pv.key;
    X.api("/api/x/chat/preview", { id: S.chat.id, card: card.id, state: !!withState }).then(function (r) {
      if (!S.pv || S.pv.key !== key) return;
      S.side.hidden = false;
      if (!r || !r.ok) {
        S.side.textContent = "";
        S.side.appendChild(el("div", { cls: "x-ch-dim", text: "预览出不来：" + ((r && r.msg) || "原因不明") }));
        return;
      }
      X.pages.preview(S.side, r, function () { loadPreview(card, true); });
    });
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
    var sig = JSON.stringify([S.enabled, S.projects, S.sel, S.chats, S.chat, S.note, S.limits, S.modelReady, S.writing, S.models, S.model]);
    if (sig === S.sig) return;
    S.sig = sig;
    var off = S.enabled === false;
    S.top.hidden = S.foot.hidden = off;
    if (off) {
      S.log.textContent = "";
      S.log.appendChild(el("div", { cls: "x-ch-dim x-ch-note", text: "对话没有开启。开启以后，可以在这里打字问情况：助手用只读的方式看面板上的数据，再回答你。会调用模型，会花钱。" }));
      S.log.appendChild(el("button", { cls: "btn sm", type: "button", text: "去档案页打开", onclick: function () { X.show("archive"); } }));
      S.side.hidden = true;
      return;
    }
    drawTop();
    drawLog();
    drawFoot();
    syncPages();
    syncPreview();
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
      S.side = el("div", { cls: "x-ch-side", hidden: true });          // 右边：有待确认的「保留页面」卡片时显示预览
      S.root = el("div", { cls: "x-ch-wrap" }, [el("div", { cls: "x-ch" }, [S.top, S.log, S.foot]), S.side]);
      box.appendChild(S.root);
      S.sig = "";
      load().then(function () { if (S.chat) return refresh(); }).then(poll);
      return;
    }
    // 面板每次刷新数据都会走到这里：对话不跟着面板数据变，只在闲着的时候顺手更新一下清单
    var a = document.activeElement;
    if (!busy() && !(a && S.root.contains(a) && (a.tagName === "TEXTAREA" || a.tagName === "INPUT" || a.tagName === "SELECT"))) load();
  }

  X.chat = { open: open };
  X.view("chat", "对话", "✎", render);
})();
