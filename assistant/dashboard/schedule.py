"""定时任务：到点自动跑一个标准操作。

- 只能跑操作目录里有的标准操作，参数照样要过来源校验；执行走第 5 步的执行器，所以「永远确认」照常生效：
  定时触发的操作要确认的，就停在预览或者那一步，等使用者到指令页确认。
- 每项一天最多跑一次。到点后超过宽限时间还没跑成（例如电脑关着），当天就不补跑了。
- 指令没有开启时什么都不做。
"""
import re
import time
from datetime import datetime

import command
import conf
import extend
import opcatalog
import runner
import store

STATE_NAME = "schedule_state.json"
_AT = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _items_ok(v):
    seen = set()
    for it in v:
        if not isinstance(it, dict):
            return "每一项要是一组键值"
        name = str(it.get("name") or "").strip()
        if not name or name in seen:
            return "每一项要有一个不重复的名字"
        seen.add(name)
        if not _AT.match(str(it.get("at") or "")):
            return f"「{name}」的时间要写成 HH:MM"
        days = it.get("days", [])
        if not isinstance(days, list) or any(isinstance(d, bool) or d not in (1, 2, 3, 4, 5, 6, 7) for d in days):
            return f"「{name}」的星期要是 1 到 7 的清单（空表示每天）"
        if not str(it.get("op") or "").strip() or not str(it.get("project") or "").strip():
            return f"「{name}」要写明项目和标准操作"
        if not isinstance(it.get("params", {}), dict):
            return f"「{name}」的参数要是一组键值"
    return ""


def _at_least(n):
    return lambda v: "" if v >= n else f"不能小于 {n}"


conf.define("schedule.items", [], scope="personal", check=_items_ok, label="定时任务",
            help="到点自动跑一个标准操作。每项：名字、时间（HH:MM）、星期（1 到 7，空表示每天）、项目、标准操作、参数、是否启用。"
                 "操作本身要确认的，到点后会停下来等你确认。")
conf.define("schedule.grace_min", 120, scope="personal", check=_at_least(1), label="定时任务：到点后多久之内还可以跑",
            help="到点时没跑成（例如电脑关着），在这么多分钟之内恢复了还会跑；超过就当天不跑了。")


def _state():
    st = store.load_json(store.path(STATE_NAME), {})
    return st if isinstance(st, dict) else {}


def items():
    return [it for it in (conf.get("schedule.items") or []) if isinstance(it, dict)]


def due(now=None):
    """到点、今天还没跑过、还在宽限时间里的项"""
    now = now or time.time()
    dt = datetime.fromtimestamp(now)
    today, st, grace = dt.strftime("%Y-%m-%d"), _state(), conf.get("schedule.grace_min") * 60
    out = []
    for it in items():
        if it.get("enabled") is False or (st.get(it["name"]) or {}).get("day") == today:
            continue
        days = it.get("days") or []
        if days and dt.isoweekday() not in days:
            continue
        h, m = str(it["at"]).split(":")
        at = dt.replace(hour=int(h), minute=int(m), second=0, microsecond=0).timestamp()
        if at <= now <= at + grace:
            out.append(it)
    return out


def _mark(item, now, result):
    st = _state()
    st[item["name"]] = {"day": datetime.fromtimestamp(now).strftime("%Y-%m-%d"), "ts": now,
                        "ok": bool(result.get("ok")), "msg": str(result.get("msg") or "")[:300], "run": result.get("run") or ""}
    live = {it["name"] for it in items()}
    store.save_json(store.path(STATE_NAME), {k: v for k, v in st.items() if k in live})


def run_item(item, now=None, deps=None):
    """跑一项。不管成不成，今天都算跑过了（失败了不会每分钟重试一遍）。返回 {"ok", "msg", "run"}。"""
    now = now or time.time()
    res = _run(item, deps)
    _mark(item, now, res)
    if not res["ok"]:
        extend.note_error("schedule:" + str(item.get("name")), RuntimeError(res["msg"]))
        try:
            extend.CTX.notify("定时任务没有跑成", str(item.get("name") or ""), res["msg"])
        except Exception as ex:
            extend.note_error("schedule:notify", ex)
    return res


def _run(item, deps):
    project, name = str(item.get("project") or ""), str(item.get("op") or "")
    decl = opcatalog.get(name)
    if not decl or not opcatalog.fits(decl, project):
        return {"ok": False, "msg": f"标准操作「{name}」不存在，或者不适用于这个项目", "run": ""}
    ok, params, missing = opcatalog.resolve(decl, project, item.get("params") or {})
    if not ok:
        return {"ok": False, "msg": "参数不全或者不在可选范围里：" + "、".join(str(m) for m in missing),
                "run": ""}
    rec = runner.create(project, [(decl, params)], "定时：" + str(item.get("name") or ""))
    if rec["auto"]:
        rec, _ = runner.advance(rec["id"], deps if deps is not None else (runner.DEPS or None))
    if rec["status"] == "failed":
        step = rec["steps"][rec["cursor"]]
        return {"ok": False, "msg": f"「{step.get('label') or step.get('run')}」失败：{step.get('msg') or ''}", "run": rec["id"]}
    waiting = rec["status"] in ("preview", "waiting_confirm")
    return {"ok": True, "msg": "在等你确认" if waiting else "已开始", "run": rec["id"]}


@extend.loop(60, "schedule")
def tick(now=None, deps=None):
    if not command.enabled():
        return 0
    n = 0
    for it in due(now):
        try:
            run_item(it, now, deps)
        except Exception as ex:
            extend.note_error("schedule:" + str(it.get("name")), ex)
            _mark(it, now or time.time(), {"ok": False, "msg": repr(ex)})
        n += 1
    return n


@extend.route("GET", "/api/x/schedule")
def api_list(query, body):
    st = _state()
    return 200, {"ok": True, "enabled": command.enabled(),
                 "items": [dict(it, last=st.get(it["name"]) or None) for it in items()]}
