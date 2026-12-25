"""来源接入：只读地去看外部系统里有什么（列对象）、现在怎么样（读状态）。

- 来源的种类写死在各自的文件里（这一版只有构建系统），在这里登记。新增一种来源要改代码。
- 每个来源提供：scan(范围, 上限, deps) 列对象；state(对象清单, 上限, deps) 读状态；actions() 自带的动作说明（这一版没有地方用）。
  都只读。对外的请求经 deps 里注入的函数，测试里是假的。
- 默认关。关着时不调来源的任何函数，也就不发任何请求。
- 一次扫描的结果存在数据目录 scans/<编号>.json。对话里后面的工具按编号引用它：页面和档案的内容从存下的结果里取，
  不从模型的话里取。
- 状态不存盘，只在内存里缓存一小会儿，连点刷新时不重复请求。
"""
import os
import re
import secrets
import threading
import time

import conf
import extend
import store

OFF_MSG = "扫描没有开启"
DIR_NAME = "scans"
KEEP = 20                    # 最多留最近多少次扫描的结果
_ID_RE = re.compile(r"^s\d{8}-\d{6}-[0-9a-f]{4}$")


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


conf.define("connect.enabled", False, scope="personal", label="扫描外部系统",
            help="开着时，对话里可以只读地去看构建系统里有哪些任务、最近一次构建的结果。关着时不向外部系统发任何请求。")
conf.define("connect.scan_max_objects", 200, scope="personal", check=_between(10, 2000), label="扫描：一次最多收多少个对象")
conf.define("connect.scan_max_depth", 4, scope="personal", check=_between(1, 8), label="扫描：文件夹最多往下找几层")
conf.define("connect.scan_max_requests", 50, scope="personal", check=_between(5, 500), label="扫描：一次最多发多少个请求")
conf.define("connect.timeout_s", 15, scope="personal", check=_between(3, 120), label="扫描：每个请求最多等多少秒")
conf.define("connect.state_cache_s", 20, scope="personal", check=_between(0, 600), label="扫描：状态缓存多少秒",
            help="这段时间里再看同一个对象的状态，不重新请求。手动点刷新不受它限制。")
conf.define("connect.register_max", 20, scope="personal", check=_between(1, 30), label="扫描：一张卡片最多登记多少个对象到档案")

SOURCES = {}
DEPS = {}                    # 测试往这里放假的取数函数；空着时各个来源用自己的默认实现
_state_cache = {}            # (种类, 对象标识) -> (取的时间, 状态)
_mu = threading.Lock()


def enabled():
    return bool(conf.get("connect.enabled"))


def register(kind, label, scan, state, actions, scope_help="", origin=None, ready=None, archive=None):
    """登记一种来源。origin(deps) 给出这个来源配置的那台服务器的地址；ready(deps) 给出 (配置好了没有, 原因)；
    archive 是 {"key": 档案里的配置项, "entry": 把一个对象变成档案里一项的函数, "urls": 取档案里已经登记的地址的函数}，
    没有就表示这种来源的对象不能登记到档案。"""
    SOURCES[kind] = {"kind": kind, "label": str(label or kind), "scan": scan, "state": state, "actions": actions,
                     "scope_help": str(scope_help or ""), "origin": origin, "ready": ready, "archive": archive}
    return kind


def limits():
    return {"max_objects": conf.get("connect.scan_max_objects"), "max_depth": conf.get("connect.scan_max_depth"),
            "max_requests": conf.get("connect.scan_max_requests"), "timeout": conf.get("connect.timeout_s")}


def origin(kind, deps=None):
    src = SOURCES.get(kind)
    if not src or not callable(src["origin"]):
        return ""
    try:
        return str(src["origin"](deps if deps is not None else DEPS) or "").rstrip("/")
    except Exception:
        return ""


def describe():
    out = []
    for kind in sorted(SOURCES):
        s = SOURCES[kind]
        try:
            ok, why = s["ready"](DEPS) if callable(s["ready"]) else (True, "")
        except Exception as ex:
            extend.note_error("connect:ready:" + kind, ex)
            ok, why = False, "读不到配置"
        out.append({"kind": kind, "label": s["label"], "ready": bool(ok), "why": str(why or ""), "scope": s["scope_help"],
                    "can_archive": bool(s["archive"])})
    return out


# ---------- 扫描 ----------

def _path(sid):
    return store.path(DIR_NAME, sid + ".json")


def get_scan(sid):
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        return None
    rec = store.load_json(_path(sid), None)
    return rec if isinstance(rec, dict) and rec.get("id") == sid and isinstance(rec.get("objects"), list) else None


def _prune():
    try:
        names = sorted((n[:-5] for n in os.listdir(store.path(DIR_NAME)) if n.endswith(".json") and _ID_RE.match(n[:-5])),
                       reverse=True)
    except OSError:
        return
    for sid in names[KEEP:]:
        try:
            os.remove(_path(sid))
        except OSError:
            pass


def scan(kind, scope, deps=None, now=None):
    """按范围列出一个来源里的对象。返回 {ok, msg, scan}；不抛异常。成功的结果存下来，scan["id"] 是它的编号。"""
    out = {"ok": False, "msg": "", "scan": None}
    if not enabled():
        return dict(out, msg=OFF_MSG)
    src = SOURCES.get(kind)
    if not src:
        return dict(out, msg="不认识的来源：" + str(kind)[:40])
    try:
        got = src["scan"](scope, limits(), deps if deps is not None else DEPS)
    except Exception as ex:
        extend.note_error("connect:scan:" + kind, ex)
        return dict(out, msg="扫描的时候出错了，没有拿到结果")
    got = got if isinstance(got, dict) else {}
    if not got.get("ok"):
        return dict(out, msg=str(got.get("msg") or "没有扫成")[:300])
    now = now if now is not None else time.time()
    rec = {"id": "s" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2), "kind": kind,
           "scope": got.get("scope") or {}, "objects": [o for o in got.get("objects") or [] if isinstance(o, dict)],
           "folders": [str(f) for f in got.get("folders") or []], "truncated": str(got.get("truncated") or ""),
           "notes": [str(n) for n in got.get("notes") or []][:20], "ts": now}
    store.save_json(_path(rec["id"]), rec)
    _prune()
    return dict(out, ok=True, scan=rec)


# ---------- 状态 ----------

def state(kind, objects, deps=None, force=False, now=None):
    """读一批对象现在的状态。返回 {ok, msg, states: {对象标识: 状态 或 {"error": 原因}}, ts}；不抛异常。"""
    now = now if now is not None else time.time()
    out = {"ok": False, "msg": "", "states": {}, "ts": now}
    if not enabled():
        return dict(out, msg=OFF_MSG)
    src = SOURCES.get(kind)
    if not src:
        return dict(out, msg="不认识的来源：" + str(kind)[:40])
    objects = [o for o in objects or [] if isinstance(o, dict) and o.get("id")]
    ttl, states, need = conf.get("connect.state_cache_s"), {}, []
    with _mu:
        for o in objects:
            hit = _state_cache.get((kind, o["id"]))
            if hit and not force and now - hit[0] < ttl:
                states[o["id"]] = hit[1]
            else:
                need.append(o)
    if need:
        try:
            got = src["state"](need, limits(), deps if deps is not None else DEPS)
        except Exception as ex:
            extend.note_error("connect:state:" + kind, ex)
            got = {}
        got = got if isinstance(got, dict) else {}
        with _mu:
            for o in need:
                st = got.get(o["id"])
                st = st if isinstance(st, dict) else {"error": "没有取到"}
                states[o["id"]] = st
                if "error" not in st:
                    _state_cache[(kind, o["id"])] = (now, st)
    return dict(out, ok=True, states=states)


@extend.route("GET", "/api/x/connect/sources")
def api_sources(query, body):
    return 200, {"ok": True, "enabled": enabled(), "sources": describe()}


import connect_jenkins      # noqa: E402,F401  import 时登记构建系统这一种来源
