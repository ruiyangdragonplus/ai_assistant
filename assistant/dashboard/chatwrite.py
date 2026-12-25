"""对话里会改东西的工具。每个工具一个动作，都落到面板已经在用的后台入口上。

- 这里的工具不会被直接执行：对话先用 preview 出一张卡片，使用者点了按钮以后才调 fn（见 chattools.py）。
- preview 只读。卡片上的文字全部在这里按参数和当时的数据写，不用模型的话。对象不在了、不是本人的、
  状态不对，抛 chattools.Refuse，原因会原样显示。执行前 preview 会再跑一遍。
- 后台的入口从扩展点 extend.CTX 上取，不直接 import server。入口里原有的校验照旧生效，这里的检查只是提前说明原因。
"""
import json

import chattools
import conf
import extend

Refuse = chattools.Refuse
import opcatalog
import replypolicy

register = chattools.register
SCOPE_NAMES = {"personal": "个人", "project": "项目"}
OWN_PREFIX = "chat."            # 对话自己的设置不能在对话里改：被带偏的模型不该能提出放宽自己的上限
# 这几项决定「能不能做、要不要确认」。让模型能提出改它们，等于让模型能提出「以后这件事不用问我」。
LOCKED = {"commands": "登记的命令决定助手能运行什么，请到档案页改",
          "ops.auto": "把一个操作升成自动有专门的一步",
          "jenkins.jobs": "构建任务用「登记到档案」来加；要改已有的请到档案页",
          "schedule.items": "定时任务请到它自己的页面改"}
GROW_ONLY = ("ops.always_confirm",)      # 清单只能加项，不能减：减了就是少确认
DIFF_MAX = 12
TEXT_LEN, TITLE_LEN, PROMPT_LEN, REPLY_LEN = 1000, 60, 2000, 2000
SNOOZE_DEFAULT_MIN = 60

_PROJECT = {"name": "project", "kind": "project", "label": "项目"}
_show, _t = chattools._show, chattools._t


# ---------- 公用 ----------

def _entry(name):
    """后台的一个入口。没有接上时不出卡片。"""
    if not extend.CTX.has(name):
        raise Refuse("这个功能后台没有接上，现在做不了")
    return getattr(extend.CTX, name)


def _auto():
    """任务引擎的入口。从这里调的都带上「从对话来」，流水里来源记成打字而不是按钮。"""
    api = _entry("auto_api")
    return lambda action, body: api(action, dict(body, via="chat"))


def _ret(got, done=""):
    """入口返回的是 (成不成, {msg, …})。"""
    ok = bool(got[0]) if isinstance(got, (tuple, list)) and got else False
    res = got[1] if isinstance(got, (tuple, list)) and len(got) > 1 and isinstance(got[1], dict) else {}
    return {"ok": ok, "msg": str(res.get("msg") or (done if ok else "没有成功")), "res": res}


def _snapshot():
    snap = extend.CTX.snapshot()
    return snap if isinstance(snap, dict) else {}


def _req_group(root, open_only=False):
    """同一件事的需求消息。返回 (消息清单, 标题, 群名, 项目)；找不到时清单是空的。"""
    mine = set(chattools._projects())
    items = [r for r in _snapshot().get("requirements") or []
             if isinstance(r, dict) and (r.get("req_root") or r.get("message_id")) == root and (r.get("project") or "") in mine
             and (not open_only or (r.get("show") and not r.get("handled")))]
    if not items:
        return [], "", "", ""
    items.sort(key=lambda i: i.get("when") or "")
    lead = next((i for i in items if (i.get("ai") or {}).get("title")), items[0])
    title = (lead.get("ai") or {}).get("title") or lead.get("clean_content") or lead.get("content") or ""
    return items, _t(title), _t(lead.get("chat"), 40), str(lead.get("project") or "")


def _task(tid):
    t = next((x for x in chattools._tasks() if str(x.get("id")) == tid), None)
    if not t:
        raise Refuse("没有找到这个编号的任务")
    return t


# ---------- 只动助手自己的数据 ----------

def _conf_target(a, env, need_value):
    key = a["key"]
    scope = a.get("scope") or "personal"
    project = (a.get("project") or env.get("project") or "") if scope == "project" else ""
    d = next((x for x in conf.describe(project or None) if x["key"] == key), None)
    if not d:
        raise Refuse("没有这个设置：" + key)
    if key.startswith(OWN_PREFIX):
        raise Refuse("对话自己的设置不能在对话里改，请到档案页改")
    if key in LOCKED:
        raise Refuse(f"「{d['label']}」不能在对话里改：{LOCKED[key]}")
    if key in GROW_ONLY and not need_value:
        raise Refuse(f"「{d['label']}」只能加项，不能恢复成空的")
    if scope == "project" and not project:
        raise Refuse("要改项目这一层的设置，得说明是哪个项目")
    value = a.get("value")
    if need_value:
        if isinstance(value, str):      # 模型把数字、是否写成了文字时，按这一项的类型认一下；认不出的原样交给配置系统去拒绝
            low = value.strip().lower()
            try:
                if d["kind"] in ("list", "dict"):
                    value = json.loads(value)
                elif d["kind"] == "int":
                    value = int(low)
                elif d["kind"] == "float":
                    value = float(low)
                elif d["kind"] == "bool" and low in ("是", "开", "true", "否", "关", "false"):
                    value = low in ("是", "开", "true")
            except ValueError:
                pass
        why = conf.problem(scope, key, value, project or None)
        if why:
            raise Refuse(why)
        if key in GROW_ONLY and not set(_keys(d["value"])) <= set(_keys(value)):
            raise Refuse(f"「{d['label']}」只能加项，不能去掉已有的。要去掉请到档案页改")
    return d, scope, project, value


def _keys(v):
    return [json.dumps(x, ensure_ascii=False, sort_keys=True) for x in v] if isinstance(v, list) else []


def _diff(old, new):
    """清单或键值表改了什么：一行一处。两边不是同一种形状时返回空（按整体从什么改成什么写）。"""
    out = []
    if isinstance(old, dict) and isinstance(new, dict):
        out += [f"加：{k} = {_show(new[k])}" for k in new if k not in old]
        out += [f"去掉：{k}（原来是 {_show(old[k])}）" for k in old if k not in new]
        out += [f"改：{k}：{_show(old[k])} → {_show(new[k])}" for k in new if k in old and old[k] != new[k]]
    elif isinstance(old, list) and isinstance(new, list):
        was, now = _keys(old), _keys(new)
        out += [f"加：{_show(x)}" for x, k in zip(new, now) if k not in was]
        out += [f"去掉：{_show(x)}" for x, k in zip(old, was) if k not in now]
        if not out and was != now:
            out.append("内容一样，顺序变了")
    return out


def _where(scope, project):
    return "改在：" + (f"项目「{project}」这一层" if scope == "project" else "个人这一层")


def _conf_set_card(a, env):
    d, scope, project, value = _conf_target(a, env, True)
    head = [f"设置：{d['label']}（{d['key']}）", d["help"]]
    if isinstance(value, (list, dict)) and type(value) is type(d["value"]):     # 清单和键值表：写差别，不写整个值
        if value == d["value"]:
            raise Refuse("和现在的值一样，不用改")
        diff = _diff(d["value"], value)
        if len(diff) > DIFF_MAX:
            diff = diff[:DIFF_MAX] + [f"还有 {len(diff) - DIFF_MAX} 处改动没有列出", "改动太多，建议到档案页改"]
        return {"title": "改设置：" + d["label"], "lines": head + diff + [_where(scope, project)]}
    return {"title": "改设置：" + d["label"],
            "lines": head + ["现在的值：" + _show(d["value"]), "改成：" + _show(value), _where(scope, project)]}


def _conf_set(a, env):
    d, scope, project, value = _conf_target(a, env, True)
    ok, msg = conf.put(scope, d["key"], value, project or None, by="text")
    return {"ok": ok, "msg": msg}


def _conf_reset_card(a, env):
    d, scope, project, _ = _conf_target(a, env, False)
    why = conf.problem(scope, d["key"], d["default"], project or None)       # 这一层能不能设：借保存的检查来判断
    if why and "不能在" in why:
        raise Refuse(why)
    if conf.source(d["key"], project or None) != scope:
        raise Refuse(f"「{d['label']}」在这一层没有单独设过，不用恢复")
    return {"title": "恢复设置：" + d["label"],
            "lines": [f"设置：{d['label']}（{d['key']}）", "现在的值：" + _show(d["value"]),
                      "去掉这一层的设置，回到下一层的值。内置默认是：" + _show(d["default"]), _where(scope, project)]}


def _conf_reset(a, env):
    d, scope, project, _ = _conf_target(a, env, False)
    ok, msg = conf.reset(scope, d["key"], project or None, by="text")
    return {"ok": ok, "msg": msg}


def _todo_done_card(a, env):
    _entry("mark_handled")
    items, title, chat, project = _req_group(a["id"], open_only=True)
    if not items:
        raise Refuse("没有找到这条需求，或者它已经处理过了")
    return {"title": "标记已处理：" + title,
            "lines": ["需求：" + title, "所在的群：" + chat, "项目：" + project, f"包含 {len(items)} 条消息",
                      "只是在面板上标记，不会回群，也不会改别的东西"]}


def _todo_done(a, env):
    items, _, _, _ = _req_group(a["id"], open_only=True)
    _entry("mark_handled")([i["message_id"] for i in items])
    return {"ok": True, "msg": "已标记为已处理"}


PROMISE_ACTS = {"done": "完成", "drop": "不再跟踪", "snooze": "推迟"}


def _promise(pid):
    for direction in ("out", "in"):
        got = extend.CTX.promises_payload(direction)
        for it in (got.get("open") if isinstance(got, dict) else None) or []:
            if isinstance(it, dict) and str(it.get("id")) == pid:
                return it, direction
    raise Refuse("没有找到这一条，或者它已经结束了")


def _promise_card(a, env):
    _entry("promise_api")
    it, direction = _promise(a["id"])
    act = a["act"]
    what = PROMISE_ACTS[act] if not (direction == "in" and act == "done") else "已经收到"
    if act == "snooze":
        what += f" {a.get('minutes') or SNOOZE_DEFAULT_MIN} 分钟"
    return {"title": ("等别人的事：" if direction == "in" else "答应别人的事：") + _t(it.get("what")),
            "lines": ["事情：" + _t(it.get("what"), 200), ("在等：" if direction == "in" else "答应了：") + _t(it.get("to"), 40),
                      "到期：" + str(it.get("due") or "")[:16], "要做的：" + what]}


def _promise_act(a, env):
    body = {"id": a["id"]}
    if a["act"] == "snooze":
        body["minutes"] = a.get("minutes") or SNOOZE_DEFAULT_MIN
    return _ret(_entry("promise_api")(a["act"], body))


# ---------- 任务引擎 ----------

# 动作 -> (给人看的名字, 任务要在什么状态, 入口的动作, 意见：must 必填 / opt 可选 / no 不用)
TASK_ACTS = {
    "go": ("确认开工", ("awaiting",), "start_go", "opt"),
    "no": ("不做", ("awaiting",), "start_no", "opt"),
    "approve": ("通过", ("review",), "apply", "no"),
    "rework": ("打回", ("review", "done", "rejected", "error"), "", "must"),
    "abandon": ("放弃", ("review", "error", "desktop"), "reject", "opt"),
    "stop": ("停止", ("diagnosing", "queued", "running"), "cancel", "no"),
    "takeover": ("桌面续接", ("review", "error"), "takeover", "no"),
    "handback": ("续接完了", ("desktop",), "takeover_done", "no"),
}


def _approve_plan(t):
    """点通过会执行什么：用任务自带的那一份（和钉钉卡片上的通过相同），不含回群。"""
    plan = t.get("plan")
    if not isinstance(plan, dict) or not isinstance(plan.get("approve"), list):
        raise Refuse("读不到这个任务点通过会执行什么，请到任务页操作")
    return plan


def _task_card(a, env):
    t = _task(a["id"])
    name, allowed, _, need = TASK_ACTS[a["act"]]
    st = str(t.get("status") or "")
    if st not in allowed:
        raise Refuse(f"这个任务现在是「{chattools.TASK_STATUS.get(st, st)}」，不能{name}")
    text = a.get("text") or ""
    if need == "must" and not text:
        raise Refuse("打回要写明哪里有问题或者补充什么")
    lines = ["任务：" + _t(t.get("title"), 120), "项目：" + str(t.get("project") or ""),
             "现在的状态：" + chattools.TASK_STATUS.get(st, st)]
    if a["act"] == "rework":
        lines.append("要做的：" + ("打回接着改（在原来的基础上继续）" if st == "review" else "打回重做（在已经结束的结果上重新做）"))
    else:
        lines.append("要做的：" + name)
    if a["act"] == "approve":
        plan = _approve_plan(t)
        names = extend.CTX.auto_payload()
        names = names.get("action_names") if isinstance(names, dict) and isinstance(names.get("action_names"), dict) else {}
        todo = [str(names.get(x) or x) for x in plan["approve"]]
        lines.append("会执行：" + ("、".join(todo) if todo else "没有要执行的动作，只是结束这个任务"))
        for x, why in (plan.get("off") or {}).items():
            lines.append(f"不会执行：{names.get(x) or x}（{why}）")
        if plan.get("reply"):
            lines.append("回群不在这里做。要回群，请到任务页点「通过并回群」")
    if need != "no" and text:
        lines.append(("理由：" if a["act"] in ("no", "abandon") else "意见：") + text)
    return {"title": f"{name}：" + _t(t.get("title")), "lines": lines}


def _task_act(a, env):
    t = _task(a["id"])
    act, text = a["act"], a.get("text") or ""
    api = _auto()
    if act == "approve":
        return _ret(api("apply", {"id": a["id"], "actions": {x: True for x in _approve_plan(t)["approve"]}}))
    if act == "rework":
        return _ret(api("feedback" if t.get("status") == "review" else "redo", {"id": a["id"], "text": text}))
    if act == "abandon":
        return _ret(api("reject", {"id": a["id"], "reason": text}))
    if act in ("go", "no"):
        return _ret(api(TASK_ACTS[act][2], {"id": a["id"], "text": text}))
    return _ret(api(TASK_ACTS[act][2], {"id": a["id"]}))


def _reopen(eid):
    mine = set(chattools._projects())
    got = extend.CTX.reopen_payload()
    it = next((r for r in (got.get("items") if isinstance(got, dict) else None) or []
               if isinstance(r, dict) and str(r.get("id")) == eid and r.get("state") == "pending" and (r.get("project") or "") in mine), None)
    if not it:
        raise Refuse("没有找到这条打回，或者它已经处理过了")
    return it


def _reopen_card(a, env):
    it = _reopen(a["id"])
    return {"title": ("开始返工：" if a["act"] == "start" else "忽略这次打回：") + _t(it.get("summary") or it.get("key")),
            "lines": ["被打回的：" + _t(it.get("summary") or it.get("key"), 120), "项目：" + str(it.get("project") or ""),
                      "打回的人：" + _t(it.get("who"), 40), "时间：" + str(it.get("at") or "")[:16],
                      "要做的：" + ("开始返工（派一个返工任务）" if a["act"] == "start" else "忽略这次打回，不返工")]}


def _reopen_act(a, env):
    _reopen(a["id"])
    return _ret(_auto()("start_reopen" if a["act"] == "start" else "dismiss_reopen", {"eid": a["id"]}))


def _mine(kind):
    got = extend.CTX.mine()
    return set((got.get(kind) if isinstance(got, dict) else None) or [])


def _handle(root, items):
    """这条需求的处理方式（研判给的或者使用者改过的）。没有给的是空串。"""
    lead = next((i for i in items if i.get("message_id") == root), items[0])
    return str(lead.get("handle") or "").strip()


def _handle_name(mode):
    try:
        import handling
        return str(handling.MODES.get(mode) or mode)
    except Exception:              # 取不到中文名时显示原来的取值，不影响出卡片
        return mode


def _dispatch_req_card(a, env):
    items, title, chat, project = _req_group(a["id"])
    if not items:
        raise Refuse("没有找到这条需求")
    if not any(i.get("message_id") in _mine("req") for i in items):
        raise Refuse("这条需求不是明确指派给你的，不能派活")
    lines = ["需求：" + title, "所在的群：" + chat, "项目：" + project, "要做的：把这条需求派给助手去做（做完以后要你审核）"]
    mode = _handle(a["id"], items)
    if mode and mode != "dev":           # 和页面派活前的提醒一样：这类需求看起来不用改代码
        lines.append(f"注意：这条需求的处理方式是「{_handle_name(mode)}」，看起来不需要改代码。派出去以后助手只会去项目里开发，不会替你回复")
    return {"title": "派活：" + title, "lines": lines}


def _dispatch_req(a, env):
    items, _, _, _ = _req_group(a["id"])
    force = bool((env.get("extra") or {}).get("force"))
    got = _ret(_auto()("start_req", {"ids": [i["message_id"] for i in items], "force": force}), "已派出")
    if not got["ok"] and got["res"].get("warn"):        # 讨论可能还没结束：入口要再确认一次
        got["again"] = {"extra": {"force": True}, "button": "仍然派活"}
    return got


def _jira(key):
    mine = set(chattools._projects())
    it = next((i for i in (_snapshot().get("jira") or {}).get("mine") or []
               if isinstance(i, dict) and i.get("key") == key and (i.get("mapped_project") or "") in mine), None)
    if not it:
        raise Refuse("你名下没有找到这个工单")
    return it


def _dispatch_jira_card(a, env):
    it = _jira(a["key"])
    return {"title": f"派活：{it['key']} " + _t(it.get("summary")),
            "lines": ["工单：" + str(it["key"]), "标题：" + _t(it.get("summary"), 120), "状态：" + _t(it.get("status"), 20),
                      "项目：" + str(it.get("mapped_project") or ""), "要做的：把这个工单派给助手去做（做完以后要你审核）"]}


def _dispatch_jira(a, env):
    _jira(a["key"])
    return _ret(_auto()("start_jira", {"key": a["key"]}), "已派出")


def _build(key):
    mine = set(chattools._projects())
    for g in _snapshot().get("build_groups") or []:
        if (g.get("project") or "") not in mine:
            continue
        for j in g.get("jobs") or []:
            if j.get("key") == key:
                if key not in _mine("build"):
                    raise Refuse("这次构建不是你触发的，不能派活")
                if j.get("status") != "failure":
                    raise Refuse("这个构建最近一次不是失败，不用派活")
                return j, str(g.get("project") or "")
    raise Refuse("没有找到这个构建")


def _dispatch_build_card(a, env):
    j, project = _build(a["key"])
    name = _t(j.get("short_name") or j.get("job"))
    return {"title": "派活：修构建 " + name,
            "lines": ["构建：" + name, "第几次：" + str(j.get("number") or ""), "状态：失败", "项目：" + project,
                      "要做的：让助手去查这次失败并修复（做完以后要你审核）"]}


def _dispatch_build(a, env):
    j, _ = _build(a["key"])
    return _ret(_auto()("start_build", {"key": a["key"], "number": str(j.get("number") or "")}), "已派出")


def _dispatch_manual_card(a, env):
    return {"title": "手动派一个任务：" + _t(a["title"]),
            "lines": ["项目：" + a["project"], "标题：" + a["title"], "任务说明：\n" + a["prompt"],
                      "要做的：让助手按上面的说明去做（做完以后要你审核）。说明不对就点不做，重新说一遍"]}


def _dispatch_manual(a, env):
    return _ret(_auto()("start_manual", {"project": a["project"], "title": a["title"], "prompt": a["prompt"]}), "已派出")


# ---------- 对外的 ----------

RUN_STATES = {"preview": "还没有开始", "running": "正在执行", "waiting": "在等结果", "waiting_confirm": "停在一步等你确认",
              "failed": "停在失败的一步", "done": "做完了", "cancelled": "已终止"}


def _op(a, env):
    import command
    if not command.enabled():
        raise Refuse("指令没有开启。到档案页打开以后才能执行标准操作")
    project = a.get("project") or env.get("project") or ""
    decl = opcatalog.get(a["name"])
    if not decl or not opcatalog.fits(decl, project):
        raise Refuse("这个项目里没有叫这个名字的标准操作")
    given = a.get("given") if isinstance(a.get("given"), dict) else {}
    _, params, missing = opcatalog.resolve(decl, project, given)
    for p in decl["params"]:                 # 要从档案里选、而档案里一个都没有登记：卡片上也没得选
        if p["name"] in missing and opcatalog.choices(p, project) == []:
            raise Refuse(f"这个操作要选「{p.get('label') or p['name']}」，但这个项目的档案里还没有登记。先登记了再执行")
    return decl, project, params, missing


BUILD_STEP = "jenkins_build"                 # 能带构建参数的那一种步骤


def _build_form(decl, project, params):
    """这个操作里触发构建的那一步用的是档案里的哪个任务，它有哪些可以改的参数。参数都选好了才知道。"""
    import pages
    for s in opcatalog.render(decl, params):
        if s["run"] == BUILD_STEP:
            jobs = conf.get(connect_key(), project=project) or {}
            entry = jobs.get(str((s.get("with") or {}).get("job") or ""))
            return pages._form(entry) if isinstance(entry, dict) else []
    return []


def connect_key():
    import connect_jenkins
    return connect_jenkins.ARCHIVE_KEY


def _build_values(a, form):
    """模型或使用者给的构建参数：只认表单里有的，逐个按档案里的定义查。返回 (和默认值不一样的那些, 不合规的原因)。"""
    import runner
    build = a.get("build") if isinstance(a.get("build"), dict) else {}
    by_name = {f["name"]: f for f in form}
    unknown = sorted(str(k) for k in build if k not in by_name)
    if unknown:
        return None, "这个任务没有这些可以改的构建参数：" + "、".join(unknown)[:120]
    chosen = {}
    for name, value in build.items():
        f = by_name[name]
        if value == f["default"]:
            continue
        why = runner.param_problem({"type": f["type"], "choices": f["choices"]}, value) if f["defined"] else \
            ("" if isinstance(value, (bool, int, float)) or (isinstance(value, str) and len(value) <= runner.PARAM_TEXT_MAX) else "要填是否、数字或文字")
        if why:
            return None, f"构建参数「{name}」{why}"
        chosen[name] = value
    return chosen, ""


def _op_card(a, env):
    decl, project, params, missing = _op(a, env)
    d = next((x for x in opcatalog.describe(project) if x["name"] == decl["name"]), {})
    lines = ["操作：" + decl["name"], _t(d.get("summary"), 200), "项目：" + (project or "不限"),
             "步骤：" + " → ".join(str(s) for s in d.get("steps") or []), "确认方式：" + str(d.get("level_name") or "")]
    fields = []
    for p in decl["params"]:                 # 操作自己的参数：有来源的是下拉，没有的是文字
        opts = opcatalog.choices(p, project)
        fields.append({"name": p["name"], "label": str(p.get("label") or p["name"]), "type": "choice" if opts is not None else "text",
                       "choices": opts or [], "value": params.get(p["name"], ""), "into": "given"})
    if missing:
        lines.append("下面的参数还没有选全，选好了再点")
    else:
        form = _build_form(decl, project, params)
        chosen, why = _build_values(a, form)
        if why:
            raise Refuse(why)
        fields += [{"name": f["name"], "label": f["name"], "type": f["type"], "choices": f["choices"],
                    "value": chosen.get(f["name"], f["default"]), "into": "build"} for f in form]
        if form:
            lines.append("下面的构建参数可以改，没改的用档案里的默认值")
    return {"title": "执行标准操作：" + decl["name"], "lines": lines, "button": "开始执行", "fields": fields}


def _op_run(a, env):
    import runner
    decl, project, params, missing = _op(a, env)
    if missing:
        labels = [str(p.get("label") or p["name"]) for p in decl["params"] if p["name"] in missing]
        return {"ok": False, "msg": "还差参数：" + "、".join(labels)}
    chosen, why = _build_values(a, _build_form(decl, project, params))
    if why:
        return {"ok": False, "msg": why}
    deps = runner.DEPS or None
    rec = runner.create(project, [(decl, params)], "对话里：" + decl["name"],
                        step_with={BUILD_STEP: {"params": chosen}} if chosen else None, src="text")
    rec, msg = runner.confirm(rec["id"], deps)        # 卡片上点的就是「开始前确认」；每一步要不要再确认仍然由运行器定
    if msg or not rec:
        return {"ok": False, "msg": msg or "没有开始"}
    run = runner.view(rec)
    bad = next((s for s in run["steps"] if s.get("status") == "failed"), None)
    tail = f"：{bad.get('label') or ''}，{bad.get('msg') or ''}" if bad else ""
    return {"ok": run["status"] != "failed", "msg": f"运行记录 {run['id']}，{RUN_STATES.get(run['status'], run['status'])}{tail}。详情在指令页"}


def _reply_target(a, env):
    _entry("reply_api")
    items, title, chat, project = _req_group(a["id"])
    if not items:
        raise Refuse("没有找到这条需求")
    if replypolicy.decide(a.get("text") or "", project or None)["action"] == "skip":
        raise Refuse("这类回复在这个项目里设成了不处理，对话里不发")
    return items, title, chat, project


def _reply_card(a, env):
    _, title, chat, project = _reply_target(a, env)
    return {"title": "回复：" + title, "button": "发送", "edit": {"name": "text", "label": "回复正文", "must": True},
            "lines": ["需求：" + title, "回到的群：" + chat, "项目：" + project,
                      "会引用原消息并 @ 提需求的人；末尾会带上消息标识：" + replypolicy.marker(),
                      "发出以后这条需求会标记为已处理。发出去收不回来"]}


def _reply_send(a, env):
    items, _, _, _ = _reply_target(a, env)
    text = (a.get("text") or "").strip()
    if not text:
        return {"ok": False, "msg": "正文是空的，没有发送"}
    api, ids = _entry("reply_api"), [i["message_id"] for i in items]
    info = _ret(api("prepare", {"ids": ids}))
    if not info["ok"]:
        return {"ok": False, "msg": "没有发送：" + info["msg"]}
    res = info["res"]
    return _ret(api("send", {"ids": ids, "content": text, "at": res.get("at") or [], "target": res.get("target"),
                             "direct": res.get("direct"), "mark_done": True}), "已发送")


def _reply_draft(a, env):
    items, _, _, _ = _reply_target(a, env)
    got = _ret(_entry("reply_api")("draft", {"ids": [i["message_id"] for i in items]}))
    return {"ok": got["ok"], "text": str(got["res"].get("text") or ""), "note": str(got["res"].get("note") or ""), "msg": got["msg"]}


# ---------- 登记 ----------

_ID = {"name": "id", "kind": "text", "label": "编号", "required": True, "max": 80}

register("conf_set", "改设置", "改一项助手的设置。key 用「看设置」结果里的名字；value 是新值，清单和键值表要给改完以后的整个值。"
         "scope 不填是个人层。"
         "名字以 chat. 开头的设置（对话自己的）在这里改不了：不要请求，直接告诉使用者到档案页改。", [
    {"name": "key", "kind": "text", "label": "设置的名字", "required": True, "max": 80},
    {"name": "value", "kind": "any", "label": "新的值", "required": True},
    {"name": "scope", "kind": "choice", "label": "改在哪一层", "choices": sorted(SCOPE_NAMES)}, _PROJECT],
    _conf_set, writes=True, preview=_conf_set_card)
register("conf_reset", "恢复设置", "去掉一项设置在某一层的值，回到下一层的值。", [
    {"name": "key", "kind": "text", "label": "设置的名字", "required": True, "max": 80},
    {"name": "scope", "kind": "choice", "label": "哪一层", "choices": sorted(SCOPE_NAMES)}, _PROJECT],
    _conf_reset, writes=True, preview=_conf_reset_card)
register("todo_done", "标记已处理", "把一条需求标记为已处理。id 用「看待办」结果里需求的编号。", [_ID],
         _todo_done, writes=True, preview=_todo_done_card)
register("promise_act", "处理承诺", "处理一条答应别人的事或者在等别人的事。act：done 完成（等别人的事是已经收到），drop 不再跟踪，snooze 推迟。", [
    _ID, {"name": "act", "kind": "choice", "label": "动作", "required": True, "choices": sorted(PROMISE_ACTS)},
    {"name": "minutes", "kind": "int", "label": "推迟多少分钟", "min": 15, "max": 10080}],
    _promise_act, writes=True, preview=_promise_card)
register("task_act", "处理任务",
         "处理助手的一个任务。act：go 确认开工，no 不做，approve 通过，rework 打回（text 必填），abandon 放弃，stop 停止，"
         "takeover 到桌面版接着做，handback 桌面版做完了。text 是你的意见或理由。", [
             _ID, {"name": "act", "kind": "choice", "label": "动作", "required": True, "choices": sorted(TASK_ACTS)},
             {"name": "text", "kind": "text", "label": "意见或理由", "max": TEXT_LEN}],
         _task_act, writes=True, preview=_task_card)
register("reopen_act", "处理返工", "处理一条被打回、等决定的事。act：start 开始返工，dismiss 忽略这次打回。", [
    _ID, {"name": "act", "kind": "choice", "label": "动作", "required": True, "choices": ["dismiss", "start"]}],
    _reopen_act, writes=True, preview=_reopen_card)
register("dispatch_req", "按需求派活", "把一条指派给使用者的需求派给助手去做。id 用「看待办」结果里需求的编号。", [_ID],
         _dispatch_req, writes=True, preview=_dispatch_req_card)
register("dispatch_jira", "按工单派活", "把使用者名下的一个工单派给助手去做。", [
    {"name": "key", "kind": "text", "label": "工单键", "required": True, "max": 40}],
    _dispatch_jira, writes=True, preview=_dispatch_jira_card)
register("dispatch_build", "按构建派活", "让助手去修一次失败的构建。key 用「看构建」结果里的编号。", [
    {"name": "key", "kind": "text", "label": "构建的编号", "required": True, "max": 200}],
    _dispatch_build, writes=True, preview=_dispatch_build_card)
register("dispatch_manual", "手动派一个任务", "别的工具都对不上、要动手改代码的事：写清楚标题和任务说明，派给助手去做。", [
    dict(_PROJECT, required=True), {"name": "title", "kind": "text", "label": "标题", "required": True, "max": TITLE_LEN},
    {"name": "prompt", "kind": "text", "label": "任务说明", "required": True, "max": PROMPT_LEN}],
    _dispatch_manual, writes=True, preview=_dispatch_manual_card)
register("op_run", "执行标准操作", "开始执行一个标准操作。name 用「看操作目录」结果里的名字。使用者说了用哪个任务、哪个分支之类的，"
         "填进 given 和 build；没说的留空，卡片上可以选。", [
    {"name": "name", "kind": "text", "label": "操作的名字", "required": True, "max": 60}, _PROJECT,
    {"name": "given", "kind": "any", "label": "操作自己的参数（键值表，键用「看操作目录」里的参数名）"},
    {"name": "build", "kind": "any", "label": "构建参数（键值表，例如分支；使用者没说就不要填）"}],
    _op_run, writes=True, preview=_op_card)
register("reply_send", "回复", "在群里回复一条需求。id 用需求的编号；text 是正文，可以留空让使用者在卡片上写或者让助手起草。", [
    _ID, {"name": "text", "kind": "text", "label": "回复正文", "max": REPLY_LEN}],
    _reply_send, writes=True, preview=_reply_card, helper=_reply_draft, helper_label="让助手起草")
