/* 交还提示条：你在桌面对话里接着做的事，做完以后在这里点「交还」。
 *
 * 只在「只认明确的交还」打开时出现（默认关：页面和原来一样）。只用交还自己的接口（/api/x/handback）。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.onData !== "function" || X.handback) return;
  var el = X.el;
  var bar = null, sig = "", busy = false;

  function draw(st) {
    var items = (st && st.explicit && st.items) || [];
    var next = JSON.stringify(items);
    if (next === sig) return;
    sig = next;
    if (bar) { bar.remove(); bar = null; }
    if (!items.length) return;
    bar = el("div", { cls: "x-hb" }, [el("div", { cls: "x-hb-title", text: "你在桌面处理的事" })].concat(items.map(function (i) {
      return el("div", { cls: "x-hb-row" }, [
        el("span", { cls: "x-hb-name", text: (i.project ? i.project + " · " : "") + i.title }),
        i.handed ? el("span", { cls: "x-note", text: "已交还" })
          : el("button", { cls: "btn sm", type: "button", text: "交还", onclick: function () { handBack(i.id); } })
      ]);
    })));
    document.body.appendChild(bar);
  }

  function refresh() {
    if (busy) return;
    X.api("/api/x/handback").then(draw, function () {});
  }

  function handBack(id) {
    busy = true;
    X.api("/api/x/handback", { id: id }).then(function (r) {
      busy = false;
      X.toast((r && r.msg) || "没有成功", r && r.ok ? "" : "err");
      refresh();
    }, function () { busy = false; });
  }

  X.handback = { refresh: refresh };
  X.onData(refresh);
  refresh();
})();
