// 助手写的界面里的交互。这一段是面板自己的脚本，放在沙箱框里运行；助手写的内容里不会有脚本，
// 框里的策略也只认这一段的内容摘要。助手在标签上写标记（data-filter 这些），这里看到了就在那儿放控件。
//
// 这个文件要守的规矩（有测试直接搜这个文件）：
// 一、页面上的文字只用 textContent 写，元素只用 createElement 造，不把任何文字当成标签或代码。
// 二、不联网，不动页面的地址，不开窗口。
// 三、标记的值只当文字用：拿去和固定的几个词比，或者显示出来。
// 和外层页面只说四种话：准备好了、高度、触发、界面状态；只听一种：开始。
(function () {
  "use strict";
  var doc = document, up = window.parent, MARK = "csm-pagekit";
  var slice = Array.prototype.slice;
  var own = Object.prototype.hasOwnProperty;
  var STATES = { failure: "失败", unstable: "不稳定", running: "进行中", aborted: "已中止", success: "成功", never: "还没有构建过", unknown: "还不知道" };
  var ORDER = ["failure", "unstable", "running", "aborted", "success", "never", "unknown"];
  var SORTS = { name: "按名字", state: "按状态", when: "按时间" };
  var KEYS = { state: "data-state", project: "data-project" };
  var ui = { filter: { state: "", project: "" }, search: "", sort: "", view: "" };
  var runnable = Object.create(null);
  var painters = [];                      // 每种控件一个「按现在的状态重画自己」的函数

  function has(o, k) { return own.call(o, k); }
  function all(sel) { return slice.call(doc.querySelectorAll(sel)); }
  function attr(e, name) { return String(e.getAttribute(name) || ""); }
  function text(v, max) { return typeof v === "string" ? v.slice(0, max) : ""; }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  function show(e, on) { if (on) e.style.removeProperty("display"); else e.style.setProperty("display", "none", "important"); }
  function make(tag, cls, label) {
    var e = doc.createElement(tag);
    if (cls) e.className = cls;
    if (label != null) e.textContent = String(label);
    return e;
  }
  function send(type, more) {
    var m = { x: MARK, type: type }, k;
    for (k in (more || {})) if (has(more, k)) m[k] = more[k];
    up.postMessage(m, "*");
  }
  function rank(code) { var i = ORDER.indexOf(code); return i < 0 ? ORDER.length : i; }

  var items = all("[data-item]");
  var views = all("[data-view]");
  var counts = all("[data-count]");
  var runs = all("[data-run]");
  var viewNames = [];
  views.forEach(function (e) { var n = attr(e, "data-view"); if (n && viewNames.indexOf(n) < 0) viewNames.push(n); });

  // 一排可以点的选项
  function chips(box, options, current, pick) {
    clear(box);
    box.classList.add("kit-row");
    options.forEach(function (o) {
      var b = make("button", "kit-chip" + (o.value === current ? " kit-on" : ""), o.label);
      b.type = "button";
      b.addEventListener("click", function () { pick(o.value); });
      box.appendChild(b);
    });
  }

  all("[data-filter]").forEach(function (box) {
    var key = attr(box, "data-filter");
    if (!has(KEYS, key)) return;
    painters.push(function () {
      var seen = Object.create(null), values = [], ids = Object.create(null), total = 0;
      items.forEach(function (e) {
        var v = attr(e, KEYS[key]), id = attr(e, "data-id");
        if (!v || ids[id + "\n" + v]) return;         // 同一个对象在几个视图里各出现一次，只数一次
        ids[id + "\n" + v] = true;
        if (!seen[v]) { seen[v] = 0; values.push(v); }
        seen[v] += 1;
        total += 1;
      });
      if (key === "state") values.sort(function (a, b) { return rank(a) - rank(b); });
      var options = [{ value: "", label: "全部 " + total }].concat(values.map(function (v) {
        return { value: v, label: (key === "state" && has(STATES, v) ? STATES[v] : v) + " " + seen[v] };
      }));
      chips(box, options, ui.filter[key], function (v) { ui.filter[key] = v; apply(true); });
    });
  });

  all("[data-search]").forEach(function (box) {
    clear(box);
    var input = make("input", "kit-input");
    input.type = "search";
    input.placeholder = "按名字找";
    input.maxLength = 100;
    input.addEventListener("input", function () { ui.search = input.value; apply(true); });
    box.appendChild(input);
    painters.push(function () { if (input.value !== ui.search) input.value = ui.search; });
  });

  all("[data-sort]").forEach(function (box) {
    var keys = attr(box, "data-sort").split(" ").filter(function (k) { return has(SORTS, k); });
    painters.push(function () {
      var options = [{ value: "", label: "原来的顺序" }].concat(keys.map(function (k) { return { value: k, label: SORTS[k] }; }));
      chips(box, options, ui.sort, function (v) { ui.sort = v; apply(true); });
    });
  });

  all("[data-views]").forEach(function (box) {
    painters.push(function () {
      chips(box, viewNames.map(function (n) { return { value: n, label: n }; }), ui.view, function (v) { ui.view = v; apply(true); });
    });
  });

  painters.push(function () {
    runs.forEach(function (box) {
      clear(box);
      var item = box.closest("[data-item]");
      var id = item ? attr(item, "data-id") : "";
      if (!id || !runnable[id]) return;               // 现在不能触发的，什么都不放
      var b = make("button", "kit-btn", "触发");
      b.type = "button";
      b.title = "点了以后到上面的清单里看预览、填参数、确认";
      b.addEventListener("click", function () { send("run", { id: id }); });
      box.appendChild(b);
    });
  });

  function compare(a, b) {
    var r = 0;
    if (ui.sort === "name") r = attr(a, "data-name").localeCompare(attr(b, "data-name"));
    else if (ui.sort === "state") r = rank(attr(a, "data-state")) - rank(attr(b, "data-state"));
    else if (ui.sort === "when") {                    // 新的在前，没有时间的在最后
      var x = attr(a, "data-when"), y = attr(b, "data-when");
      r = x === y ? 0 : !x ? 1 : !y ? -1 : x < y ? 1 : -1;
    }
    return r || items.indexOf(a) - items.indexOf(b);
  }

  // 排序：对象留在各自的父元素里，只在原来放对象的那几个位置之间换，不动父元素里别的东西
  function reorder() {
    var parents = [];
    items.forEach(function (e) { if (e.parentNode && parents.indexOf(e.parentNode) < 0) parents.push(e.parentNode); });
    parents.forEach(function (p) {
      var mine = slice.call(p.children).filter(function (e) { return items.indexOf(e) >= 0; });
      var holes = mine.map(function (e) { var h = doc.createTextNode(""); p.replaceChild(h, e); return h; });
      mine.slice().sort(compare).forEach(function (e, i) { p.replaceChild(e, holes[i]); });
    });
  }

  function size() { send("height", { h: Math.ceil(doc.body.offsetHeight) + 4 }); }

  function apply(tell) {
    if (viewNames.length && viewNames.indexOf(ui.view) < 0) ui.view = viewNames[0];
    views.forEach(function (e) { show(e, attr(e, "data-view") === ui.view); });
    var word = ui.search.trim().toLowerCase(), shown = Object.create(null), n = 0;
    items.forEach(function (e) {
      var ok = (!ui.filter.state || attr(e, "data-state") === ui.filter.state) &&
        (!ui.filter.project || attr(e, "data-project") === ui.filter.project) &&
        (!word || attr(e, "data-name").toLowerCase().indexOf(word) >= 0);
      show(e, ok);
      var id = attr(e, "data-id");
      if (ok && !shown[id]) { shown[id] = true; n += 1; }
    });
    reorder();
    counts.forEach(function (e) { e.textContent = String(n); });
    painters.forEach(function (paint) { paint(); });
    if (tell) send("ui", { ui: ui });
    size();
  }

  window.addEventListener("message", function (e) {
    var d = e.data;
    if (e.source !== up || !d || typeof d !== "object" || d.x !== MARK || d.type !== "init") return;
    runnable = Object.create(null);
    if (Array.isArray(d.runnable)) {
      d.runnable.slice(0, 500).forEach(function (id) { if (typeof id === "string") runnable[id] = true; });
    }
    var u = d.ui;
    if (u && typeof u === "object") {
      var f = u.filter && typeof u.filter === "object" ? u.filter : {};
      ui.filter.state = text(f.state, 40);
      ui.filter.project = text(f.project, 100);
      ui.search = text(u.search, 100);
      ui.sort = typeof u.sort === "string" && has(SORTS, u.sort) ? u.sort : "";
      ui.view = text(u.view, 40);
    }
    apply(false);
  });
  window.addEventListener("resize", size);
  doc.addEventListener("toggle", size, true);         // 折叠展开以后高度会变

  apply(false);
  send("ready");
})();
