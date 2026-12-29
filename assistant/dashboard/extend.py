"""扩展点：新功能从这里接进后台，不再往 server.py、autorun.py、index.html 里加业务代码。

- route()：登记一个接口，路径必须以 /api/x/ 开头；
- loop()：登记一个后台循环，统一起线程、统一兜异常；
- on_start()：登记启动时调用一次的函数；
- bind()：server.py 把自己的函数交进来，新模块从 CTX 上取，不直接 import server；
- dispatch()：server.py 的 do_GET / do_POST 把 /api/x/ 和 /x/ 开头的请求转到这里。

前端脚本放在同目录的 x/ 下，由 /x/<文件名> 提供，只认这个目录里实际存在的 .js 和 .css。
"""
import importlib
import json
import os
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "x")
STATIC_TYPES = {".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}

# 功能模块：各自在 import 时登记路由、循环和启动函数。某一个加载失败不影响别的。
FEATURES = ["stats_api", "oplog_bridge", "observe", "opstats", "patrol", "command",
            "replypolicy", "estimate", "schedule", "handback", "ladder", "connect", "pages", "chat",
            "backfill"]

ROUTES = {}        # (方法, 路径) -> 处理函数
LOOPS = []         # (名字, 间隔秒, 函数)
STARTERS = []
ERRORS = []        # 最近的加载和运行错误，健康检查和测试用
_loaded = False
_started = False
_guard = threading.Lock()


class _Ctx:
    """server.py 交进来的函数。没绑定的名字取到的是一个什么都不做、返回 None 的函数，
    这样只挂接口处理类的临时实例和单元测试不会因为没绑定而报错。"""

    def __init__(self):
        self._fns = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._fns.get(name) or _noop

    def has(self, name):
        return name in self._fns


def _noop(*a, **k):
    return None


CTX = _Ctx()


def bind(**fns):
    CTX._fns.update({k: v for k, v in fns.items() if v is not None})


def unbind(*names):
    for n in names or list(CTX._fns):
        CTX._fns.pop(n, None)


def route(method, path):
    if not path.startswith("/api/x/"):
        raise ValueError("扩展接口的路径必须以 /api/x/ 开头：" + path)

    def deco(fn):
        ROUTES[(method.upper(), path)] = fn
        return fn
    return deco


def loop(every, name=None):
    def deco(fn):
        LOOPS.append((name or fn.__name__, float(every), fn))
        return fn
    return deco


def on_start(fn):
    STARTERS.append(fn)
    return fn


def note_error(where, ex):
    ERRORS.append({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "where": where, "error": repr(ex)[:300]})
    del ERRORS[:-50]


def load():
    """加载功能模块（登记路由）。不起线程。可以重复调用。"""
    global _loaded
    with _guard:
        if _loaded:
            return
        _loaded = True
    for name in FEATURES:
        try:
            importlib.import_module(name)
        except Exception as ex:      # 一个功能坏了不能拖垮整个后台
            note_error("load:" + name, ex)


def handles(path):
    return path.startswith("/api/x/") or path.startswith("/x/")


def static(path):
    """/x/<文件名> -> (内容, 类型)；不认的返回 None。"""
    name = path[len("/x/"):]
    if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
        return None
    ctype = STATIC_TYPES.get(os.path.splitext(name)[1].lower())
    if not ctype:
        return None
    full = os.path.join(STATIC_DIR, name)
    if not os.path.isfile(full):
        return None
    with open(full, "rb") as f:
        return f.read(), ctype


def call(method, path, query=None, body=None):
    """找到处理函数并调用，返回 (状态码, 字典)。测试直接调它。"""
    load()
    fn = ROUTES.get((method.upper(), path))
    if not fn:
        return 404, {"ok": False, "msg": "没有这个接口"}
    try:
        code, obj = fn(query or {}, body or {})
        return int(code), obj
    except Exception as ex:
        note_error(f"{method} {path}", ex)
        return 500, {"ok": False, "msg": f"处理出错：{ex!r}"[:300]}


def dispatch(handler, method, path, query=None, body=None):
    """server.py 调它。handler 是接口处理类的实例，用它的 send() 回包。"""
    if path.startswith("/x/"):
        hit = static(path) if method.upper() == "GET" else None
        if not hit:
            return handler.send(404, '{"ok":false,"msg":"not found"}')
        return handler.send(200, hit[0], hit[1])
    code, obj = call(method, path, query, body)
    return handler.send(code, json.dumps(obj, ensure_ascii=False))


def _run_loop(name, every, fn):
    while True:
        try:
            fn()
        except Exception as ex:
            note_error("loop:" + name, ex)
            try:
                traceback.print_exc()
            except Exception:
                pass
        time.sleep(every)


def start():
    """后台主入口调一次：加载功能模块，调启动函数，起循环线程。"""
    global _started
    load()
    with _guard:
        if _started:
            return
        _started = True
    for fn in list(STARTERS):
        try:
            fn()
        except Exception as ex:
            note_error("start:" + getattr(fn, "__name__", "?"), ex)
    for name, every, fn in list(LOOPS):
        threading.Thread(target=_run_loop, args=(name, every, fn), daemon=True, name="x-" + name).start()


@route("GET", "/api/x/health")
def _health(query, body):
    return 200, {"ok": True, "features": list(FEATURES), "routes": sorted(f"{m} {p}" for m, p in ROUTES),
                 "loops": [n for n, _, _ in LOOPS], "started": _started, "errors": ERRORS[-10:]}
