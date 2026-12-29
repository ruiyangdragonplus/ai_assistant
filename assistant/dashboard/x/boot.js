/* 钉钉私人助手 · 前端扩展入口
 *
 * 面板的大页面上游还在频繁改动，新界面一律写在本目录的独立脚本里，由这个文件统一接进去。
 * 它往页面上放一个全局对象 CSMX：
 *
 *   CSMX.view(id, title, icon, render, opts)  登记一个视图：左侧导航加一项，内容区加一个视图。
 *                                             视图第一次显示时才调用 render(容器)，之后每次显示、
 *                                             以及面板数据刷新后（它是当前视图时）再调用。
 *                                             opts.badge() 可选，返回角标上的数字，返回空串或 0 时不显示。
 *   CSMX.api(path, body)                      body 不给是 GET，给了是 POST；返回解析好的 JSON；
 *                                             连不上或返回的不是 JSON 时得到 {ok:false, msg}，不抛异常。
 *   CSMX.esc(s)                               转义（页面自己有就用页面的）。
 *   CSMX.el(tag, attrs, children)             用 DOM 接口建元素，文字一律进 textContent。
 *   CSMX.toast(msg, kind)                     提示条（页面自己有就用页面的）；kind 是 "err" 时多留一会儿。
 *   CSMX.wrap(name, after)                    包一层页面的全局函数：原函数照常执行、返回值原样返回，
 *                                             做完以后调用 after(参数数组, 结果)。
 *   CSMX.onData(fn)                           面板每次刷新数据后调用 fn(数据)。
 *   CSMX.data() / CSMX.badges() / CSMX.show(id)   取面板当前数据 / 重算角标 / 切到某个扩展视图。
 *   CSMX.project()                            顶栏现在选的项目；没选是空串。
 *   CSMX.unview(id)                           去掉一个用 view 登记的视图；它正显示着就回到页面的第一个视图。
 *   CSMX.extlink(text, url, origin)           建一个在新窗口打开的外部链接。url 必须在 origin 之下，否则只给一段文字。
 *                                             origin 要用后台接口给的那个，不能用数据里带的。
 *
 * 不是面板页面（找不到导航或视图容器）时只提供 api、esc、el，别的什么都不做。
 */
(function () {
  "use strict";

  // ======================================================================
  // 功能脚本清单：每加一个功能，就在这里加一个文件名。按顺序加载，某一个加载失败不影响后面的。
  // ======================================================================
  var FEATURES = [
    "stats.js",
    "archive.js",
    "backfill.js",
    "patrol.js",
    "command.js",
    "handback.js",
    "ladder.js",
    "pages.js",
    "chat.js"
  ];
  var STYLE = "x.css";
  var BASE = "/x/";
  var VIEW_KEY = "csmx_view";        // 上次停在哪个扩展视图；刷新页面后回到它

  if (window.CSMX) return;           // 防重复加载

  var doc = document;
  var own = Object.prototype.hasOwnProperty;

  function warn(what, err) {
    try {
      if (err === undefined) console.warn("[CSMX] " + what);
      else console.warn("[CSMX] " + what, err);
    } catch (e) { /* 没有控制台也不要紧 */ }
  }

  function errText(e) {
    return String((e && e.message) || e || "未知错误").slice(0, 200);
  }

  // ---------- 转义 ----------
  var ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  function escFallback(s) {
    return String(s === null || s === undefined ? "" : s).replace(/[&<>"']/g, function (c) { return ESC_MAP[c]; });
  }

  // 页面自己的转义函数叫 esc，是页面脚本顶层的 const：不挂在 window 上，但别的脚本能直接用名字取到
  function pageEsc(s) {
    try {
      if (typeof esc === "function") return String(esc(s));
    } catch (e) { /* 取不到就用自己的 */ }
    return escFallback(s);
  }

  // ---------- 建元素 ----------
  var URL_ATTRS = { href: 1, src: 1, action: 1, formaction: 1, poster: 1, data: 1 };

  function sameOriginPath(v) {
    v = String(v);
    return v.charAt(0) === "#" || (v.charAt(0) === "/" && v.charAt(1) !== "/" && v.charAt(1) !== "\\");
  }

  function append(node, kids) {
    if (kids === null || kids === undefined || kids === false) return;
    if (Array.isArray(kids)) {
      for (var i = 0; i < kids.length; i++) append(node, kids[i]);
    } else if (typeof kids === "object" && kids.nodeType) {
      node.appendChild(kids);
    } else {
      node.appendChild(doc.createTextNode(String(kids)));
    }
  }

  // attrs：cls / class 是类名，text 是文字，style 可以给对象，on 开头且值是函数的是事件；
  // 值是 null / undefined / false 的跳过，true 表示只写属性名。children 可以是字符串、元素或它们的数组。
  function el(tag, attrs, children) {
    var node = doc.createElement(tag);
    if (attrs) {
      for (var k in attrs) {
        if (!own.call(attrs, k)) continue;
        var v = attrs[k];
        if (v === null || v === undefined || v === false) continue;
        if (k === "cls" || k === "class" || k === "className") {
          node.className = String(v);
        } else if (k === "text") {
          node.textContent = String(v);
        } else if (k === "style" && typeof v === "object") {
          for (var p in v) if (own.call(v, p)) node.style[p] = v[p];
        } else if (k.slice(0, 2) === "on") {
          // 事件只接受函数；字符串形式的事件属性一律不写，免得数据被当成脚本执行
          if (typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (own.call(URL_ATTRS, k.toLowerCase())) {
          // 地址类属性只接受本页面的路径，不让数据把页面带到别处
          if (sameOriginPath(v)) node.setAttribute(k, String(v));
        } else if (k === "value") {
          node.value = v;
        } else if (k === "checked" || k === "disabled" || k === "hidden") {
          node[k] = true;
        } else if (v === true) {
          node.setAttribute(k, "");
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    append(node, children);
    return node;
  }

  // ---------- 请求 ----------
  // 和页面自己的 post() 一样：POST 带 Content-Type: application/json，请求体是 JSON；不需要别的请求头。
  function api(path, body) {
    if (typeof path !== "string" || !sameOriginPath(path) || path.charAt(0) !== "/") {
      return Promise.resolve({ ok: false, msg: "只能请求本页面的接口" });
    }
    var opt = body === undefined
      ? { method: "GET", cache: "no-store" }
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    var req;
    try {
      req = fetch(path, opt);
    } catch (e) {
      return Promise.resolve({ ok: false, msg: "请求没有发出去：" + errText(e) });
    }
    return Promise.resolve(req).then(function (resp) {
      return resp.text().then(function (txt) {
        var data;
        try {
          data = JSON.parse(txt);
        } catch (e) {
          return { ok: false, msg: "后台返回的不是 JSON（HTTP " + resp.status + "）", status: resp.status };
        }
        if (data === null || typeof data !== "object") {
          return { ok: false, msg: "后台返回的内容不对（HTTP " + resp.status + "）", status: resp.status };
        }
        if (!resp.ok && !Array.isArray(data)) {
          if (data.ok === undefined) data.ok = false;
          if (!data.msg) data.msg = String(data.error || ("HTTP " + resp.status));
        }
        return data;
      });
    }).then(null, function (e) {
      return { ok: false, msg: "连不上后台：" + errText(e) };
    });
  }

  var X = { api: api, esc: pageEsc, el: el };
  window.CSMX = X;

  // ---------- 找导航和视图容器；找不到说明不是面板页面，到此为止 ----------
  var NAV = null;
  var HOST = null;
  try {
    NAV = doc.getElementById("nav") || doc.querySelector("nav.nav");
    var firstView = doc.querySelector(".view[id^='view-']");
    HOST = firstView ? firstView.parentNode : null;
  } catch (e) {
    NAV = HOST = null;
  }
  if (!NAV || !HOST) return;

  var bootAt = Date.now();

  // ---------- 提示条 ----------
  var ownToastTimer = 0;

  function ownToast(text, ms) {
    var box = doc.getElementById("csmx-toast");
    if (!box) {
      box = el("div", { cls: "x-toast", id: "csmx-toast", role: "status" });
      doc.body.appendChild(box);
    }
    box.textContent = text;
    box.hidden = false;
    clearTimeout(ownToastTimer);
    ownToastTimer = setTimeout(function () { box.hidden = true; }, ms);
  }

  function toast(msg, kind) {
    var text = String(msg === null || msg === undefined ? "" : msg);
    var ms = (kind === "err" || kind === "error") ? 8000 : 2800;       // 页面的习惯：失败的提示多留一会儿
    try {
      if (typeof window.toast === "function" && doc.getElementById("toast")) {
        window.toast(text, ms);                                         // 页面的 toast(msg, 毫秒)
        return;
      }
    } catch (e) { /* 页面的提示条用不了就用自己的 */ }
    try { ownToast(text, ms); } catch (e2) { warn("提示条显示不出来：" + text, e2); }
  }

  // ---------- 包一层全局函数 ----------
  function runAfter(name, after, args, result) {
    try {
      after(args, result);
    } catch (e) {
      warn("包在 " + name + " 后面的逻辑出错（不影响原操作）", e);
    }
  }

  // 原函数照常执行并返回原返回值。返回的是 Promise 就等它完成再调 after(参数数组, 结果)，否则立刻调。
  // 原函数抛异常、或它返回的 Promise 失败时，after 不调用，异常和失败原样留给调用方。
  function wrap(name, after) {
    var orig = window[name];
    if (typeof orig !== "function" || typeof after !== "function") return false;
    var wrapped = function () {
      var args = Array.prototype.slice.call(arguments);
      var ret = orig.apply(this, args);
      var thenable = false;
      try { thenable = !!ret && typeof ret.then === "function"; } catch (e) { thenable = false; }
      if (thenable) {
        // 只挂「成功」这一头：失败时不替调用方吞掉，控制台里该有的报错照旧会有
        try {
          ret.then(function (val) { runAfter(name, after, args, val); });
        } catch (e) {
          warn("没能等到 " + name + " 的结果", e);
        }
      } else {
        runAfter(name, after, args, ret);
      }
      return ret;
    };
    wrapped.__csmxOrig = orig;
    try {
      window[name] = wrapped;
    } catch (e) {
      warn("包不住 " + name, e);
      return false;
    }
    return window[name] === wrapped;
  }

  // ---------- 面板数据 ----------
  // 面板的数据是页面脚本顶层的 let D，同样不在 window 上，用名字直接取
  function pageData() {
    try {
      if (typeof D !== "undefined") return D;
    } catch (e) { /* 取不到就当没有 */ }
    return null;
  }

  // 顶栏选中的项目同样是页面脚本顶层的 let；没选、取不到都是空串
  function pageProject() {
    try {
      if (typeof PROJ_FILTER === "string") return PROJ_FILTER;
    } catch (e) { /* 取不到就当没选 */ }
    return "";
  }

  var listeners = [];

  function onData(fn) {
    if (typeof fn !== "function") return false;
    listeners.push(fn);
    return true;
  }

  // ---------- 视图 ----------
  var views = {};          // "x-<id>" -> 视图记录
  var order = [];
  var restored = false;

  function isActive(v) {
    return !!(v && v.el && v.el.classList && v.el.classList.contains("active"));
  }

  function current() {
    for (var i = 0; i < order.length; i++) if (isActive(views[order[i]])) return views[order[i]];
    return null;
  }

  function renderFailed(v, e) {
    warn("视图「" + v.title + "」渲染出错", e);
    try {
      if (!v.el.firstChild) v.el.appendChild(el("div", { cls: "empty", text: "这个页面没能显示出来，详情见控制台。" }));
    } catch (e2) { /* 连提示都放不上就算了 */ }
  }

  function draw(v) {
    try {
      var r = v.render(v.el);
      if (r && typeof r.then === "function") r.then(null, function (e) { renderFailed(v, e); });
    } catch (e) {
      renderFailed(v, e);
    }
  }

  function badges() {
    for (var i = 0; i < order.length; i++) {
      var v = views[order[i]];
      var val = "";
      if (v.opts && typeof v.opts.badge === "function") {
        try { val = v.opts.badge(); } catch (e) { warn("视图「" + v.title + "」的角标出错", e); val = ""; }
      }
      var text = (val === null || val === undefined || val === false || val === 0 || val === "0") ? "" : String(val);
      v.badge.textContent = text;
      v.badge.hidden = !text;
    }
  }

  // 页面的 switchView 只认它自己标题表里的视图，不认识的会退回「今日待办」。
  // 所以登记视图时把标题也登进那张表（表是页面脚本顶层的 const 对象，可以加属性）。
  function registerTitle(v) {
    try {
      if (typeof VIEW_TITLES === "object" && VIEW_TITLES) {
        VIEW_TITLES[v.vid] = v.title;
        return true;
      }
    } catch (e) { /* 表取不到就自己切 */ }
    return false;
  }

  function each(list, fn) {
    for (var i = 0; i < list.length; i++) fn(list[i]);
  }

  // 页面的 switchView 用不了时自己切：和它做的事一样，只是不动页面自己记的「当前视图」
  function manualShow(v) {
    each(doc.querySelectorAll(".nav-item[data-view]"), function (b) {
      b.classList.toggle("active", b.getAttribute("data-view") === v.vid);
    });
    each(doc.querySelectorAll(".view"), function (s) {
      s.classList.toggle("active", s.id === "view-" + v.vid);
    });
    var t = doc.getElementById("viewTitle");
    if (t) t.textContent = v.title;
  }

  // 每次切视图之后：记住停在哪，轮到扩展视图就渲染它
  function afterSwitch() {
    var cur = current();
    try {
      if (cur) localStorage.setItem(VIEW_KEY, cur.vid);
      else localStorage.removeItem(VIEW_KEY);
    } catch (e) { /* 存不了不影响使用 */ }
    if (cur) draw(cur);
  }

  var switchWrapped = false;

  function show(vid) {
    var v = views[vid] || views["x-" + vid];
    if (!v) return false;
    var done = false;
    if (v.known && switchWrapped && typeof window.switchView === "function") {
      try {
        window.switchView(v.vid);           // 包过了，切完会自动走 afterSwitch
        done = isActive(v);
      } catch (e) {
        warn("页面的 switchView 出错，改为自己切换", e);
      }
    }
    if (!done) {
      manualShow(v);
      afterSwitch();
    }
    return true;
  }

  function view(id, title, icon, render, opts) {
    var key = String(id === null || id === undefined ? "" : id).replace(/[^A-Za-z0-9_-]/g, "");
    if (!key || typeof render !== "function") {
      warn("登记视图的参数不对：" + String(id));
      return null;
    }
    var vid = "x-" + key;
    if (views[vid]) {
      warn("视图重复登记：" + key);
      return views[vid].handle;
    }
    var v = { id: key, vid: vid, title: String(title || key), render: render, opts: opts || {} };
    // 结构和类名与页面现有的导航项一致
    v.badge = el("span", { cls: "nav-badge", id: "nb-" + vid, hidden: true });
    v.nav = el("button", { cls: "nav-item", "data-view": vid, title: v.title }, [
      el("span", { cls: "nav-ico", text: icon === null || icon === undefined ? "" : icon }),
      el("span", { cls: "nav-lbl", text: v.title }),
      v.badge
    ]);
    v.nav.onclick = function () { show(vid); };
    v.el = el("section", { cls: "view", id: "view-" + vid });
    NAV.appendChild(v.nav);
    HOST.appendChild(v.el);
    v.known = registerTitle(v);
    v.handle = { id: key, viewId: vid, el: v.el, show: function () { return show(vid); } };
    views[vid] = v;
    order.push(vid);
    badges();

    // 刷新页面前停在这个视图上：回到它（页面自己启动时不认识它，已经退回了默认视图）
    var saved = null;
    try { saved = localStorage.getItem(VIEW_KEY); } catch (e) { saved = null; }
    if (saved === vid && !restored && Date.now() - bootAt < 10000) {
      restored = true;
      setTimeout(function () {
        try { if (!current()) show(vid); } catch (e) { warn("没能回到上次的视图", e); }
      }, 0);
    }
    return v.handle;
  }

  // 去掉一个登记过的视图（生成的页面被删掉时用）
  function unview(id) {
    var key = String(id === null || id === undefined ? "" : id).replace(/[^A-Za-z0-9_-]/g, "");
    var vid = "x-" + key;
    var v = views[vid];
    if (!v) return false;
    var wasActive = isActive(v);
    try { if (v.nav.parentNode) v.nav.parentNode.removeChild(v.nav); } catch (e) { warn("导航项去不掉：" + key, e); }
    try { if (v.el.parentNode) v.el.parentNode.removeChild(v.el); } catch (e2) { warn("视图去不掉：" + key, e2); }
    delete views[vid];
    order = order.filter(function (x) { return x !== vid; });
    try { if (typeof VIEW_TITLES === "object" && VIEW_TITLES) delete VIEW_TITLES[vid]; } catch (e3) { /* 表取不到就算了 */ }
    try { if (localStorage.getItem(VIEW_KEY) === vid) localStorage.removeItem(VIEW_KEY); } catch (e4) { /* 存不了不影响 */ }
    if (wasActive) {
      var first = NAV.querySelector(".nav-item[data-view]");
      try { if (first) first.click(); } catch (e5) { warn("没能回到默认的视图", e5); }
    }
    return true;
  }

  // 外部链接：只有地址在 origin 之下、并且是 http / https 的才做成链接，别的只给文字。
  // 这里不认数据里自称的来源：origin 由调用方从后台的接口拿。
  function extlink(text, url, origin) {
    var label = String(text === null || text === undefined ? "" : text);
    var u = typeof url === "string" ? url : "";
    var o = typeof origin === "string" ? origin.replace(/\/+$/, "") : "";
    var ok = /^https?:\/\/[^\s]+$/.test(u) && /^https?:\/\/[^\s\/]+/.test(o) && (u === o || u.indexOf(o + "/") === 0);
    if (!ok) return el("span", { text: label });
    var a = doc.createElement("a");
    a.href = u;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = label;
    return a;
  }

  // ---------- 接到页面上 ----------
  // 切视图：页面的 switchView 做完以后看一眼现在是谁
  switchWrapped = wrap("switchView", function () { afterSwitch(); });

  // 数据刷新：页面每次拿到新数据都会调 renderAll
  var dataWrapped = wrap("renderAll", function () {
    var data = pageData();
    for (var i = 0; i < listeners.length; i++) {
      try { listeners[i](data); } catch (e) { warn("数据刷新后的回调出错", e); }
    }
    badges();
    var cur = current();
    if (cur) draw(cur);
  });
  if (!dataWrapped) warn("没找到页面的刷新入口 renderAll，扩展视图不会跟着数据自动刷新");

  X.view = view;
  X.unview = unview;
  X.extlink = extlink;
  X.toast = toast;
  X.wrap = wrap;
  X.onData = onData;
  X.data = pageData;
  X.project = pageProject;
  X.badges = badges;
  X.show = show;

  // ---------- 加载样式和功能脚本 ----------
  function loadStyle() {
    if (doc.getElementById("csmx-style")) return;
    var link = doc.createElement("link");
    link.id = "csmx-style";
    link.rel = "stylesheet";
    link.href = BASE + STYLE;
    (doc.head || doc.documentElement).appendChild(link);
  }

  function loadFeatures(i) {
    if (i >= FEATURES.length) return;
    var name = FEATURES[i];
    var moved = false;
    var next = function () {
      if (moved) return;
      moved = true;
      loadFeatures(i + 1);
    };
    try {
      var s = doc.createElement("script");
      s.src = BASE + name;
      s.onload = next;
      s.onerror = function () {
        warn("功能脚本没加载上：" + name);
        next();
      };
      (doc.body || doc.documentElement).appendChild(s);
    } catch (e) {
      warn("功能脚本没加载上：" + name, e);
      next();
    }
  }

  try { loadStyle(); } catch (e) { warn("样式没加载上", e); }
  loadFeatures(0);
})();
