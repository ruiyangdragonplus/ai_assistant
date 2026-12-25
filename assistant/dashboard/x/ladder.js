/* 升级页：升级建议、降级记录、沉淀建议、目标线。
 *
 * 只用升级自己的接口（/api/x/ladder/…）。页面不写任何具体的项目和操作：都由接口给。
 * 这里所有的改动都要使用者点了才发生；降级是后台自动做的，这里只是列出来。
 */
(function () {
  "use strict";

  var X = window.CSMX;
  if (!X || typeof X.view !== "function" || X.ladder) return;
  var el = X.el;
  var S = { root: null, data: null, sig: "", seq: 0 };

  document.head.appendChild(el("link", { rel: "stylesheet", href: "/x/ladder.css" }));

  function pct(v) { return typeof v === "number" ? Math.round(v * 100) + "%" : "没有数"; }

  function editing() {
    var a = document.activeElement;
    return !!(a && S.root && S.root.contains(a) && a.tagName === "INPUT");
  }

  function load() {
    var seq = ++S.seq;
    return X.api("/api/x/ladder/state").then(function (r) {
      if (seq !== S.seq) return;
      S.data = r && r.ok ? r : null;
      draw();
    });
  }

  function post(path, body) {
    return X.api("/api/x/ladder/" + path, body || {}).then(function (r) {
      X.toast((r && r.msg) || "没有成功", r && r.ok ? "" : "err");
      S.sig = "";
      return load();
    });
  }

  function btn(text, fn, cls) { return el("button", { cls: cls || "btn sm", type: "button", text: text, onclick: fn }); }
  function title(text) { return el("div", { cls: "x-set-title", text: text }); }
  function note(text) { return el("div", { cls: "x-note", text: text }); }

  function drawSuggestions(d, box) {
    box.appendChild(title("升级建议"));
    if (!d.suggestions.length) {
      box.appendChild(note("现在没有。同一个项目、同一种操作最近 " + d.window + " 次都是原样通过，这里才会出现建议。"));
    }
    d.suggestions.forEach(function (s) {
      box.appendChild(el("div", { cls: "x-ld-card" }, [
        el("div", { cls: "x-ld-main" }, [
          el("div", {}, [el("span", { cls: "x-set-lbl", text: s.name }), el("span", { cls: "x-note", text: "　" + s.project })]),
          el("div", { cls: "x-set-help", text: "最近连续 " + s.streak + " 次原样通过（一共 " + s.n + " 次）。" +
            (s.applicable ? "升级后在这个项目里不再问「开始前确认」；发布类构建、发消息、改派工单、会改东西的命令仍然每次确认。" : s.why_not) })
        ]),
        s.applicable ? btn("升为自动", function () { post("accept", { project: s.project, op: s.op }); }) : null,
        btn("先不升", function () { post("dismiss", { project: s.project, op: s.op }); }, "btn sm ghost")
      ]));
    });
    if (d.units.length) {
      box.appendChild(el("details", { cls: "x-ld-units" }, [el("summary", { text: "各个操作攒了多少证据（" + d.units.length + "）" })]
        .concat(d.units.map(function (u) {
          return el("div", { cls: "x-ld-row" }, [el("span", { text: u.project + " · " + u.op }),
            el("span", { cls: "x-note", text: "连续一致 " + u.streak + " / " + d.window + "，一共 " + u.n + " 次" })]);
        }))));
    }
  }

  function drawDemotions(d, box) {
    if (!d.demotions.length) return;
    box.appendChild(title("降级记录"));
    d.demotions.forEach(function (x) {
      box.appendChild(el("div", { cls: "x-ld-row" }, [
        el("span", { text: x.project + " · " + x.name }),
        el("span", { cls: "x-note", text: new Date(x.ts * 1000).toLocaleString() + " 出了事故，已退回确认" + (x.note ? "：" + x.note : "") })
      ]));
    });
  }

  function drawDistill(d, box) {
    box.appendChild(title("沉淀建议"));
    if (!d.distill.length) box.appendChild(note("现在没有。没对上标准操作的指令，同类的一周内出现 " + d.distill_min + " 次，这里会建议做成标准操作。"));
    d.distill.forEach(function (g) {
      var kids = [
        el("div", { cls: "x-ld-main" }, [
          el("div", {}, [el("span", { cls: "x-set-lbl", text: "这一周说了 " + g.count + " 次" }), el("span", { cls: "x-note", text: "　" + g.project })]),
          el("div", { cls: "x-set-help", text: g.samples.join(" / ") }),
          g.draft ? el("pre", { cls: "x-ld-draft", text: JSON.stringify(g.draft, null, 2) }) : null
        ]),
        g.draft ? btn("存进操作目录", function () { post("save_draft", { id: g.id }); }) : btn("起草一份", function () { post("draft", { id: g.id }); }),
        btn("先不做", function () { post("dismiss_distill", { id: g.id }); }, "btn sm ghost")
      ];
      box.appendChild(el("div", { cls: "x-ld-card" }, kids));
    });
  }

  function drawGoal(d, box) {
    var g = d.goal;
    box.appendChild(title("目标线"));
    if (g.phase === "baseline") {
      box.appendChild(note("基线期：前 " + g.baseline_weeks + " 周只记录，不设目标。还差 " + g.weeks_left + " 周。"));
      return;
    }
    var vals = g.values || g.proposed || {};
    var inputs = {};
    var row = el("div", { cls: "x-ld-goal" }, Object.keys(g.names).map(function (k) {
      inputs[k] = el("input", { cls: "input", type: "number", min: "0", max: "100", step: "1" });
      inputs[k].value = typeof vals[k] === "number" ? Math.round(vals[k] * 100) : "";
      return el("label", {}, [el("span", { text: g.names[k] + " ≥ " }), inputs[k], el("span", { text: " %" })]);
    }));
    var save = btn(g.values ? "改目标线" : "接受目标线", function () {
      var out = {};
      Object.keys(inputs).forEach(function (k) { out[k] = inputs[k].value === "" ? null : Number(inputs[k].value) / 100; });
      post("goal", { values: out });
    });
    row.appendChild(save);
    var words = { proposed: "基线期过完了。下面是基线期的平均数，可以改了再接受。",
      tracking: "已经连续 " + (g.streak || 0) + " 周达到，连续 " + g.target_weeks + " 周后可以确认。",
      reached: "已连续达标 " + g.streak + " 周。", confirmed: "已确认达标（" + new Date((g.confirmed_ts || 0) * 1000).toLocaleDateString() + "）。" };
    box.appendChild(note(words[g.phase] || ""));
    box.appendChild(row);
    if (g.phase === "reached") box.appendChild(btn("确认达标", function () { post("confirm_goal"); }, "btn"));
  }

  function draw() {
    if (!S.root) return;
    var sig = JSON.stringify(S.data);
    if (sig === S.sig || editing()) return;
    S.sig = sig;
    S.root.textContent = "";
    if (!S.data) { S.root.appendChild(note("读不到升级的数据。")); return; }
    drawSuggestions(S.data, S.root);
    drawDemotions(S.data, S.root);
    drawDistill(S.data, S.root);
    drawGoal(S.data, S.root);
  }

  function render(box) {
    if (!S.root || S.root.parentNode !== box) {
      box.textContent = "";
      S.root = el("div", { cls: "x-ld" });
      box.appendChild(S.root);
      S.sig = "";
    }
    load();
  }

  X.ladder = { reload: load };
  X.view("ladder", "升级", "↑", render);
})();
