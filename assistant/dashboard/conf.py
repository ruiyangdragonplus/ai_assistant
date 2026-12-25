"""分层配置：定制信息和逻辑分开（需求文档第 10 节）。

取值的优先级从高到低：单次任务 → 项目 → 个人 → 团队 → 内置默认。
- 配置项要先 define() 登记，没登记的名字读不到也存不进去；
- 每一项有默认值，默认值等同没有这项配置时的行为；
- put() 保存前校验，不通过把原因原样返回；保存后往操作流水记一条「哪一项、从什么改成什么」；
- 标了 floor 的是安全底线项，任何一层都只能比内置默认更严，不合规的值存不进去，文件里已有的在取值时被忽略；
- 按文件修改时间缓存，改完不用重启。

已经是配置的东西（自主引擎的设置、项目清单、监听关键词、身份）留在原处，不搬到这里。
"""
import copy
import os
import threading

import store

SCOPES = ("team", "personal", "project")
_RANK = {"team": 0, "personal": 1, "project": 2}
KINDS = ("bool", "int", "float", "str", "list", "dict", "choice")
SOURCE_NAMES = {"task": "仅这一单", "project": "项目", "personal": "个人", "team": "团队",
                "template": "团队模板", "default": "内置默认"}

HERE = os.path.dirname(os.path.abspath(__file__))
TEAM_TEMPLATE = os.path.join(HERE, "..", "templates", "team.default.json")

_DEFS = {}
_cache = {}
_guard = threading.Lock()


def define(key, default, *, scope="personal", kind=None, check=None, label="", help="", choices=None, floor=None):
    """登记一个配置项。scope 是它最低可以在哪一层设置：
    team 的只能在团队层设；personal 的团队层和个人层都能设；project 的三层都能设，还能按单次任务覆盖。"""
    if scope not in SCOPES:
        raise ValueError("不认识的层：" + str(scope))
    if kind is None:
        kind = ("bool" if isinstance(default, bool) else "int" if isinstance(default, int)
                else "float" if isinstance(default, float) else "list" if isinstance(default, list)
                else "dict" if isinstance(default, dict) else "str")
    if kind not in KINDS:
        raise ValueError("不认识的类型：" + str(kind))
    if kind == "choice" and not choices:
        raise ValueError(key + " 是选项类型，要给出 choices")
    d = {"key": key, "default": default, "scope": scope, "kind": kind, "check": check, "label": label or key,
         "help": help, "choices": list(choices) if choices else None, "floor": floor}
    err = _problem(d, default, floor_too=False)
    if err:
        raise ValueError(f"{key} 的默认值不合规：{err}")
    _DEFS[key] = d
    return key


def defined(key):
    return key in _DEFS


def _coerce(d, value):
    """界面传来的值做最小的类型归整：整数给浮点项是可以的，别的不猜。"""
    if d["kind"] == "float" and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value


def _problem(d, value, floor_too=True):
    """值不合规时返回原因，合规返回空串。"""
    k = d["kind"]
    ok = {"bool": lambda v: isinstance(v, bool),
          "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
          "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
          "str": lambda v: isinstance(v, str),
          "list": lambda v: isinstance(v, list),
          "dict": lambda v: isinstance(v, dict),
          "choice": lambda v: v in (d["choices"] or [])}[k](value)
    if not ok:
        if k == "choice":
            return "只能是：" + "、".join(str(c) for c in d["choices"])
        return {"bool": "要填是或否", "int": "要填整数", "float": "要填数字", "str": "要填文字",
                "list": "要填清单", "dict": "要填键值表"}[k]
    if d["check"]:
        try:
            msg = d["check"](value)
        except Exception as ex:
            return f"校验出错：{ex!r}"[:200]
        if msg:
            return str(msg)
    if floor_too and d["floor"]:
        try:
            tight = d["floor"](d["default"], value)
        except Exception:
            tight = False
        if not tight:
            return "这是安全底线，只能设得比默认更严"
    return ""


def _file(scope, project=None):
    if scope == "team":
        return store.path("conf", "team.json")
    if scope == "personal":
        return store.path("conf", "personal.json")
    return store.path("conf", "projects", store.safe_name(project) + ".json")


def _read(p):
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return {}
    with _guard:
        hit = _cache.get(p)
        if hit and hit[0] == mt:
            return hit[1]
    data = store.load_json(p, {})
    vals = data.get("values") if isinstance(data, dict) else None
    vals = vals if isinstance(vals, dict) else {}
    with _guard:
        _cache[p] = (mt, vals)
    return vals


def _layers(d, project=None, task=None):
    """按优先级从高到低给出 (层名, 这一层的全部值)。"""
    out = []
    if d["scope"] == "project":
        if isinstance(task, dict) and isinstance(task.get("overrides"), dict):
            out.append(("task", task["overrides"]))
        if project:
            out.append(("project", _read(_file("project", project))))
    if d["scope"] in ("personal", "project"):
        out.append(("personal", _read(_file("personal"))))
    out.append(("team", _read(_file("team"))))
    out.append(("template", _read(os.path.abspath(TEAM_TEMPLATE))))
    return out


def _resolve(key, project=None, task=None):
    d = _DEFS[key]
    for name, vals in _layers(d, project, task):
        if key in vals and not _problem(d, vals[key]):
            return name, copy.deepcopy(vals[key])
    return "default", copy.deepcopy(d["default"])


def get(key, project=None, task=None):
    return _resolve(key, project, task)[1]


def source(key, project=None, task=None):
    return _resolve(key, project, task)[0]


def _write(scope, project, mutate):
    p = _file(scope, project)
    data = store.load_json(p, {})
    if not isinstance(data, dict):
        data = {}
    vals = data.get("values") if isinstance(data.get("values"), dict) else {}
    mutate(vals)
    data["values"] = vals
    if scope == "project":
        data["name"] = project
    store.save_json(p, data)
    with _guard:
        _cache.pop(p, None)


def _log(key, scope, project, old, new, by):
    try:
        import oplog
        oplog.record("config", "", src=by if by in oplog.SOURCES else "button", project=project or "",
                     args={"key": key, "scope": scope, "from": old, "to": new})
    except Exception:
        pass        # 记不上流水不能让保存失败


def _target(scope, key, project):
    d = _DEFS.get(key)
    if not d:
        return None, "没有这个配置项：" + str(key)
    if scope not in SCOPES:
        return None, "不认识的层：" + str(scope)
    if _RANK[scope] > _RANK[d["scope"]]:
        return None, f"「{d['label']}」不能在{SOURCE_NAMES[scope]}层设置"
    if scope == "project" and not str(project or "").strip():
        return None, "要指明是哪个项目"
    return d, ""


def problem(scope, key, value, project=None):
    """只检查不保存：这个值存不存得进这一层。存不进返回原因，存得进返回空串。和 put() 用的是同一套检查。"""
    d, err = _target(scope, key, project)
    if not d:
        return err
    err = _problem(d, _coerce(d, value))
    return f"「{d['label']}」{err}" if err else ""


def put(scope, key, value, project=None, by="button"):
    err = problem(scope, key, value, project)
    if err:
        return False, err
    d = _DEFS[key]
    value = _coerce(d, value)
    old = get(key, project if scope == "project" else None)
    _write(scope, project if scope == "project" else None, lambda vals: vals.__setitem__(key, value))
    _log(key, scope, project if scope == "project" else "", old, value, by)
    return True, "已保存"


def reset(scope, key, project=None, by="button"):
    """去掉这一层的设置，回到下一层的值。"""
    d, err = _target(scope, key, project)
    if not d:
        return False, err
    proj = project if scope == "project" else None
    old = get(key, proj)
    _write(scope, proj, lambda vals: vals.pop(key, None))
    _log(key, scope, proj or "", old, get(key, proj), by)
    return True, "已恢复"


def describe(project=None):
    """设置页用：每个配置项的说明、默认值、当前值、当前值来自哪一层。给了 project 就按那个项目取值。"""
    out = []
    for key in sorted(_DEFS):
        d = _DEFS[key]
        src, val = _resolve(key, project if d["scope"] == "project" else None)
        out.append({"key": key, "label": d["label"], "help": d["help"], "scope": d["scope"], "kind": d["kind"],
                    "choices": d["choices"], "default": copy.deepcopy(d["default"]), "value": val, "source": src,
                    "source_name": SOURCE_NAMES[src], "floor": bool(d["floor"])})
    return out


def project_values(project):
    """某个项目这一层自己设了哪些值（不含继承来的）。"""
    return copy.deepcopy(_read(_file("project", project)))
