"""对话里和扫描有关的工具：看来源、扫描、看页面（只读）；保留页面、登记到档案（出卡片）。

- 扫描是只读的，模型请求了就执行：它只向来源发读请求，靠「扫描外部系统」的开关和各种上限管住。
- 扫描的结果存在后台，模型拿到的是编号和前若干条。保留页面、登记到档案按编号引用它：页面里放什么、
  档案里登记什么，都从存下的结果里取，不从模型的话里取。
- 保留页面、登记到档案是会改东西的工具，走卡片：卡片上逐项写明会放进去、会登记的是什么，使用者点了才做。
"""
import copy
import hashlib
import re

import chattools
import conf
import connect
import connect_jenkins
import pages

Refuse = chattools.Refuse
register = chattools.register
_t = chattools._t
NAMES_SHOWN, SKIPS_SHOWN = 10, 10
COLUMN_NAMES = {"name": "名字", "state": "状态", "when": "时间", "link": "链接", "path": "位置"}
JOB_KIND_NAMES = {"daily": "日常", "release": "发布", "submit": "提审"}


def _split(text):
    return [x.strip() for x in re.split(r"[,\n，;；]+", str(text or "")) if x.strip()]


def _classified(rec):
    return pages.classify([copy.deepcopy(o) for o in rec["objects"] if isinstance(o, dict)], rec.get("kind"))


def _counts(objects):
    n = {}
    for o in objects:
        n[o.get("project") or "全局"] = n.get(o.get("project") or "全局", 0) + 1
    order = sorted(k for k in n if k != "全局") + (["全局"] if "全局" in n else [])
    return "、".join(f"{k} {n[k]} 个" for k in order)


def _scope_text(scope):
    scope = scope if isinstance(scope, dict) else {}
    folders = "、".join(scope.get("folders") or []) or "最顶上一层"
    return "文件夹 " + folders + (f"；名字包含「{scope['match']}」" if scope.get("match") else "")


def _scan_rec(sid):
    rec = connect.get_scan(sid)
    if not rec:
        raise Refuse("这次扫描的结果已经不在了，请重新扫描")
    return rec


# ---------- 只读的 ----------

def _source_list(a, env):
    items = [{"id": s["kind"], "title": s["label"], "status": "配置好了" if s["ready"] else "还没有配置好：" + s["why"],
              "what": s["scope"]} for s in connect.describe()]
    return {"items": items, "note": "" if connect.enabled() else "扫描没有开启，到档案页打开以后才能扫"}


def _scan(a, env):
    res = connect.scan(a["kind"], {"folders": _split(a.get("folders")), "match": a.get("match") or ""})
    if not res["ok"]:
        return {"items": [], "note": "没有扫成：" + res["msg"]}
    rec = res["scan"]
    objs = _classified(rec)
    items = [{"id": rec["id"], "title": f"这次扫描：共 {len(objs)} 个对象", "kind": "扫描",
              "what": ("按项目：" + _counts(objs)) if objs else "没有扫到任务"}]
    items += [{"id": o["id"], "name": _t(o["name"]), "path": o.get("path") or "顶层", "project": o.get("project") or "全局",
               "params": len(o.get("params") or [])} for o in objs]
    notes = [rec["truncated"]] + rec["notes"][:5]
    if rec["folders"]:
        notes.append("顶层的文件夹：" + "、".join(rec["folders"][:30]) + "。要看哪个文件夹里的任务，把文件夹名告诉我")
    notes.append("保留页面、登记到档案时，用第一条的编号指这次扫描")
    return {"items": items, "note": "；".join(n for n in notes if n)}


def _page_list(a, env):
    if not pages.enabled():
        return {"items": [], "note": "页面没有开启"}
    out = []
    for p in pages.list_all():
        decl = pages.get(p["id"]) or {}
        out.append({"id": p["id"], "title": p["title"], "count": p["count"],
                    "trigger": "允许触发" if pages.has_block(decl, "actions") else "没有允许触发",
                    "custom": "有助手写的界面" if pages.custom_text(decl) else "没有"})
    return {"items": out}


def _custom_get(a, env):
    """助手写的那一块现在的原文。接着改的时候要在原文上改，看不到就只能从头重写。"""
    if not conf.get("pages.custom_enabled"):
        return {"items": [], "note": "「助手写的界面」没有开启"}
    decl = pages.get(a["page"]) if pages.enabled() else None
    if not decl:
        return {"items": [], "note": "没有这个页面。先用「看页面」看看有哪些"}
    items = []
    for c in reversed((env or {}).get("pending") or []):          # 最新的一张在最后
        args = c.get("args") or {}
        if c.get("tool") == "page_custom" and args.get("page") == decl["id"] and args.get("html"):
            items.append({"id": decl["id"], "where": "这次对话里还没点的卡片上的（比页面上的新，使用者看着的是这一份）",
                          "html": args["html"]})
            break
    if pages.custom_text(decl):
        items.append({"id": decl["id"], "where": "页面上现在的", "html": pages.custom_text(decl)})
    return {"items": items, "note": "" if items else "这个页面上现在没有助手写的界面"}


# ---------- 保留页面 ----------

def _page_decl(a, env):
    if not pages.enabled():
        raise Refuse("页面没有开启。到档案页打开以后才能保留页面")
    rec = _scan_rec(a["scan"])
    decl, err = pages.make(rec, a["title"], a.get("icon") or "", {"project": a.get("project") or "", "match": a.get("match") or ""},
                           a.get("group_by") or "project", a.get("note") or "", env.get("chat") or "",
                           actions=a.get("actions") == "on")
    if err:
        raise Refuse(err)
    if pages.full():
        raise Refuse(f"页面数到上限了（{conf.get('pages.max')} 个），先到页面上删掉不用的")
    return rec, decl


def page_preview(a, env, with_state=False):
    """保留页面前的预览：按卡片的参数现拼一份声明，不保存。状态要另外要才取（会向来源发读请求）。
    返回给页面画的那一份；不能预览时抛 Refuse。"""
    rec, decl = _page_decl(a, env)
    states = None
    if with_state:
        got = connect.state(rec["kind"], decl["objects"])
        states = got["states"] if got["ok"] else {}
    return {"page": decl, "origin": connect.origin(rec["kind"]), "projects": pages._projects(), "connect": connect.enabled(),
            "states": states, "custom": None}


def _page_card(a, env):
    rec, decl = _page_decl(a, env)
    objs = decl["objects"]
    table = next(b for b in decl["blocks"] if b["type"] == "objects")
    note = next((b["text"] for b in decl["blocks"] if b["type"] == "note"), "")
    lines = ["来源：" + connect.SOURCES[rec["kind"]]["label"], "范围：" + _scope_text(rec.get("scope")),
             f"放进去 {len(objs)} 个对象：" + _counts(objs),
             ("前十个：" if len(objs) > NAMES_SHOWN else "分别是：") + "、".join(_t(o["name"], 40) for o in objs[:NAMES_SHOWN]),
             "页面上有：数量汇总；对象清单（列：" + "、".join(COLUMN_NAMES[c] for c in table["columns"]) +
             ("，按项目分组" if table["group_by"] == "project" else "，不分组") + "）" + ("；一段说明" if note else "")]
    if note:
        lines.append("说明：" + note)
    if pages.has_block(decl, "actions"):
        lines.append("页面上会有触发构建的按钮，只对登记过的任务。点了先出预览，确认以后才执行")
        lines.append("保留以后左侧多一个标签。不合适可以在页面上删掉")
    else:
        lines.append("保留以后左侧多一个标签。页面只能看，不能触发构建；不合适可以在页面上删掉")
    return {"title": "保留页面：" + decl["title"], "lines": lines, "button": "保留"}


def _page_save(a, env):
    _, decl = _page_decl(a, env)
    ok, msg = pages.save(decl)
    return {"ok": ok, "msg": f"已保留，左侧多了一个标签「{decl['title']}」" if ok else msg}


# ---------- 写界面 ----------

CUSTOM_HELP = ("内容只能是结构和样式：div、span、p、h1 到 h4、ul、ol、li、table 那一套、b、i、small、br、hr、style；"
               "属性只能用 class、style、title。不能有脚本、链接、图片、表单，不能出现任何地址。"
               "数据用这几种写法取：{{title}} 页面标题；{{count}} 对象总数，{{count state=\"failure\"}} 某种状态的个数；"
               "{{#each objects}}…{{/each}} 对每个对象重复一遍，里面能用 {{name}} {{path}} {{project}} {{state}} {{state_code}} "
               "{{number}} {{when}}，可以加条件如 {{#each objects project=\"某项目\" state=\"failure\"}}；"
               "循环里还能用 {{#if state=\"failure\"}}…{{/if}}。状态的代号有 success failure unstable aborted running never。"
               "属性里只能用不带条件的取值（如 class=\"row {{state_code}}\"）；不能写注释；文字里的尖括号写成 &lt;。"
               "面板有深色和浅色两种主题，文字的颜色由面板定、跟着主题变：不要设文字颜色，也不要给内容铺不透明的背景色（浅色的底上字会看不见）；"
               "要醒目就用边框的颜色，或者半透明的底色（如 background:rgba(220,60,60,.15)）。"
               "使用者要在已有界面的基础上改时，先用「看界面」拿到原文，在原文上改，没说要动的地方保持原样；新的卡片是整块换掉旧的。")
KIT_HELP = ("界面里还可以用面板提供的交互，在标签上写标记就行，你不能写脚本："
            "循环里每个对象最外面的元素写 data-item（必须写在 {{#each objects}} 里面）；"
            "一个空的容器写 data-filter=\"state\" 或 data-filter=\"project\"，那里会出现一排筛选的选项；"
            "空容器写 data-search 会出现按名字找的输入框；空容器写 data-sort=\"name state when\"（可以只写其中几个）会出现排序的选项；"
            "空元素写 data-count 会显示现在看得见的对象个数；"
            "要几种视图切换：一个空容器写 data-views，每块内容写 data-view=\"名字\"，一次只显示一块；"
            "对象里面放一个空元素写 data-run，这个对象能触发时那里会出现「触发」按钮（预览和确认在页面的清单里做）；"
            "页面上要打开了「允许触发」才有按钮，开没开在「看页面」的结果里，没开就提醒使用者到那个页面上点一下「允许触发」。"
            "折叠展开用 details 和 summary 两个标签。")
CUSTOM_HEAD = 300


def _custom_desc():
    return ("给一个已经保留的页面写一块自己排版的界面（看板、分栏、醒目的提示等）。page 用「看页面」结果里的编号。"
            + CUSTOM_HELP + (KIT_HELP if pages.kit_enabled() else ""))


def _custom_target(a, env):
    if not pages.enabled():
        raise Refuse("页面没有开启")
    if not conf.get("pages.custom_enabled"):
        raise Refuse("助手写的界面没有开启。到档案页打开「生成的页面：助手写的界面」以后才能用")
    decl = pages.get(a["page"])
    if not decl:
        raise Refuse("没有这个页面。先用「看页面」看看有哪些")
    why = pages.custom_problem(a["html"], kit=pages.kit_enabled())
    if why:
        raise Refuse("这段界面不合规：" + why)
    return decl


def custom_preview(a, env, with_state=False):
    """「写界面」的卡片还没点的时候，看它放进页面以后的样子。不保存。"""
    decl = copy.deepcopy(_custom_target(a, env))
    decl["blocks"] = [b for b in decl["blocks"] if b.get("type") != "custom"]
    decl["blocks"].append({"type": "custom", "html": a["html"], "height": a.get("height") or 320})
    kind = decl["source"]["kind"]
    states = None
    if with_state:
        got = connect.state(kind, decl["objects"])
        states = got["states"] if got["ok"] else {}
    return {"page": decl, "origin": connect.origin(kind), "projects": pages._projects(), "connect": connect.enabled(),
            "states": states, "custom": pages._custom_payload(decl, states or {})}


def _custom_card(a, env):
    decl = _custom_target(a, env)
    text = a["html"]
    used = pages.custom_canon(text, kit=True)[2] if pages.kit_enabled() else []
    how = (["用到的交互：" + "、".join(used),
            "它放在隔离的框里，联不了网。里面的控件是面板提供的，助手写的内容里没有脚本；触发的预览和确认仍然在页面的清单里"]
           if used else ["它放在隔离的框里：不带脚本，联不了网，里面没有能点的东西。页面原有的清单和按钮不受影响"])
    return {"title": "写界面：" + decl["title"], "button": "放进页面",
            "lines": ["给页面：" + decl["title"],
                      f"这一块是助手写的界面，共 {len(text)} 个字（摘要 {hashlib.sha1(text.encode('utf-8')).hexdigest()[:8]}）"] + how + [
                      ("开头：\n" if len(text) > CUSTOM_HEAD else "全文：\n") + text[:CUSTOM_HEAD],
                      "页面上原来有这样一块的话会被换掉"]}


def _custom_set(a, env):
    _custom_target(a, env)
    ok, msg = pages.set_custom(a["page"], a["html"], a.get("height"))
    return {"ok": ok, "msg": "已放进页面，打开那个标签就能看到" if ok else msg}


# ---------- 登记到档案 ----------

def _archive_plan(a, env):
    rec = _scan_rec(a["scan"])
    arch = (connect.SOURCES.get(rec["kind"]) or {}).get("archive")
    if not arch:
        raise Refuse("这种来源的对象不能登记到档案")
    project, match, kind = a["project"], (a.get("match") or "").lower(), a.get("kind") or ""
    objs = _classified(rec)
    chosen = [o for o in objs if match in o["name"].lower()] if match else [o for o in objs if o.get("project") == project]
    current = conf.get(arch["key"], project=project) or {}
    urls = {str(j.get("url") or "").rstrip("/"): name for name, j in current.items() if isinstance(j, dict)}
    add, skipped = {}, []
    for o in chosen:
        if o["name"] in current or o["name"] in add:
            skipped.append((o["name"], "已经有同样的叫法"))
        elif o["url"].rstrip("/") in urls:
            skipped.append((o["name"], f"已经登记过，叫法是「{urls[o['url'].rstrip('/')]}」"))
        else:
            add[o["name"]] = arch["entry"](o, kind)
    if not add:
        raise Refuse("没有可以登记的：" + ("；".join(f"{n}（{w}）" for n, w in skipped[:SKIPS_SHOWN]) if skipped else
                                           "按这个条件没有挑出任何对象。可以用名字里包含的字来挑"))
    if len(add) > conf.get("connect.register_max"):
        raise Refuse(f"要登记的有 {len(add)} 个，超过一张卡片的上限 {conf.get('connect.register_max')} 个。用名字里包含的字再筛一下")
    merged = dict(current)
    merged.update(add)
    why = conf.problem("project", arch["key"], merged, project)
    if why:
        raise Refuse(why)
    return arch, project, kind, add, skipped, merged


def _archive_card(a, env):
    _, project, kind, add, skipped, _ = _archive_plan(a, env)
    lines = [f"登记到：项目「{project}」的构建任务表"] + [f"{_t(name, 40)} → {entry['url']}" for name, entry in add.items()]
    lines.append("性质：" + (JOB_KIND_NAMES[kind] if kind else "没有填。按发布类对待，每次触发都要确认"))
    with_params = len([1 for e in add.values() if e.get("params")])
    if with_params:
        lines.append(f"其中 {with_params} 个任务带参数，扫到的默认值一并存下")
    if skipped:
        lines.append("跳过：" + "；".join(f"{_t(n, 40)}（{w}）" for n, w in skipped[:SKIPS_SHOWN]) +
                     (f"；还有 {len(skipped) - SKIPS_SHOWN} 个" if len(skipped) > SKIPS_SHOWN else ""))
    lines.append("已经登记的不会被覆盖")
    return {"title": f"登记到档案：{project}（{len(add)} 个）", "lines": lines, "button": "登记"}


def _archive_add(a, env):
    arch, project, _, add, _, merged = _archive_plan(a, env)
    ok, msg = conf.put("project", arch["key"], merged, project, by="text")
    return {"ok": ok, "msg": f"登记了 {len(add)} 个" if ok else msg}


# ---------- 登记 ----------

_SCAN = {"name": "scan", "kind": "text", "label": "扫描的编号", "required": True, "max": 40}
_MATCH = {"name": "match", "kind": "text", "label": "名字里包含的字", "max": connect_jenkins.MATCH_LEN}
_PROJECT = {"name": "project", "kind": "project", "label": "项目"}

register("source_list", "看来源", "列出能扫描哪些外部系统、各自有没有配置好、范围怎么写。", [], _source_list)
register("scan", "扫描", "只读地看一个外部系统里有哪些对象（构建系统里是构建任务）。folders 是文件夹路径，多个用逗号分开；"
         "不给 folders 时只看最顶上一层，返回顶层有哪些文件夹。使用者没说看哪里时先这样看一眼，或者问他。", [
             {"name": "kind", "kind": "choice", "label": "来源", "required": True, "choices": sorted(connect.SOURCES)},
             {"name": "folders", "kind": "text", "label": "文件夹路径", "max": 500}, _MATCH], _scan)
register("page_list", "看页面", "列出已经保留的页面，以及每个页面上允不允许触发、有没有助手写的界面。", [], _page_list)
register("page_custom_get", "看界面", "看一个页面上助手写的那一块的原文，以及这次对话里还没点的卡片上的那一份。要改已有的界面时先用它。"
         "page 用「看页面」结果里的编号。", [{"name": "page", "kind": "text", "label": "页面编号", "required": True}], _custom_get)
register("page_save", "保留页面", "把一次扫描的结果保留成一个只读的页面，左侧多一个标签。scan 用「扫描」结果里第一条的编号。"
         "project、match 用来只放一部分对象；不给就全放。actions 填 on 时页面上有触发构建的按钮，使用者没说要就不要填。", [
             _SCAN, {"name": "title", "kind": "text", "label": "标题", "required": True, "max": pages.TITLE_MAX},
             {"name": "icon", "kind": "text", "label": "图标（一个字符）", "max": 1}, _PROJECT, _MATCH,
             {"name": "group_by", "kind": "choice", "label": "分组", "choices": sorted(pages.GROUPS)},
             {"name": "note", "kind": "text", "label": "说明", "max": pages.NOTE_MAX},
             {"name": "actions", "kind": "choice", "label": "要不要触发按钮", "choices": ["off", "on"]}],
         _page_save, writes=True, preview=_page_card)
register("page_custom", "写界面", _custom_desc, [
             {"name": "page", "kind": "text", "label": "页面的编号", "required": True, "max": 40},
             {"name": "html", "kind": "text", "label": "界面的内容", "required": True, "max": pages.CUSTOM_MAX},
             {"name": "height", "kind": "int", "label": "高度", "min": pages.CUSTOM_HEIGHT[0], "max": pages.CUSTOM_HEIGHT[1]}],
         _custom_set, writes=True, preview=_custom_card)
register("archive_add", "登记到档案", "把一次扫描里的构建任务登记进一个项目的档案，登记以后标准操作才有任务可选。"
         "不给 match 时登记自动归到这个项目的那些；给了 match 就登记名字包含它的。kind 是性质，使用者没说就不要填。", [
             _SCAN, dict(_PROJECT, required=True), _MATCH,
             {"name": "kind", "kind": "choice", "label": "性质", "choices": sorted(JOB_KIND_NAMES)}],
         _archive_add, writes=True, preview=_archive_card)
