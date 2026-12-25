"""操作目录：标准操作的声明。一个标准操作是「几个参数 + 几个步骤」，步骤按名字引用执行器。

- 声明存在数据目录 ops/<名字>.json；仓库里 assistant/templates/ops/ 放不含项目信息的样例，
  数据目录里没有同名的声明时用样例。
- 这里只管声明：读取、校验、按叫法匹配、解析参数、把参数填进步骤。执行在 runner.py。
- 声明是数据，不是代码：执行器的种类写死在 EXECUTORS 里，声明只能按名字引用，引用不认识的就不合规。
"""
import os
import re

import archive  # noqa: F401  参数的来源是项目档案里的配置项，要先登记
import conf
import extend
import store

DIR_NAME = "ops"
TEMPLATE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "templates", "ops"))
EXECUTORS = ("jenkins_build", "jenkins_wait", "command", "ticket", "message", "agent", "patrol", "confirm")
LEVELS = ("confirm", "auto", "always_confirm")
LEVEL_NAMES = {"confirm": "开始前确认一次", "auto": "不用确认", "always_confirm": "每个写操作前都确认"}
MAX_STEPS, NAME_LEN, VALUE_LEN = 20, 40, 500
FROM_PREFIX = "project:"
_HOLE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _holes(v):
    """with 里引用了哪些 {参数}"""
    if isinstance(v, str):
        return set(_HOLE.findall(v))
    if isinstance(v, dict):
        return set().union(*[_holes(x) for x in v.values()]) if v else set()
    if isinstance(v, list):
        return set().union(*[_holes(x) for x in v]) if v else set()
    return set()


def problem(decl):
    """声明不合规时返回原因，合规返回空串。"""
    if not isinstance(decl, dict):
        return "声明要是一个键值表"
    name = decl.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > NAME_LEN or store.safe_name(name) != name:
        return f"名字要是 1 到 {NAME_LEN} 个字、能当文件名的文字"
    aliases = decl.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
        return "别的叫法要填非空文字的清单"
    if decl.get("level", "confirm") not in LEVELS:
        return "确认方式只能是：" + "、".join(LEVELS)
    projects = decl.get("projects", ["*"])
    if not isinstance(projects, list) or not all(isinstance(p, str) and p.strip() for p in projects):
        return "适用的项目要填文字的清单"
    params = decl.get("params", [])
    if not isinstance(params, list):
        return "参数要填清单"
    names = []
    for p in params:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", p["name"]):
            return "每个参数都要有英文名字"
        src = p.get("from", "")
        if not isinstance(src, str) or (src and not src.startswith(FROM_PREFIX)):
            return f"参数「{p['name']}」的来源只能写成 {FROM_PREFIX}<配置项>"
        names.append(p["name"])
    if len(set(names)) != len(names):
        return "参数的名字有重复"
    steps = decl.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        return f"步骤要有 1 到 {MAX_STEPS} 步"
    for i, s in enumerate(steps, 1):
        if not isinstance(s, dict) or s.get("run") not in EXECUTORS:
            return f"第 {i} 步的执行器不认识"
        if not isinstance(s.get("with", {}), dict):
            return f"第 {i} 步的参数要填键值表"
        unknown = _holes(s.get("with", {})) - set(names)
        if unknown:
            return f"第 {i} 步用到了没有声明的参数：" + "、".join(sorted(unknown))
    return ""


def _norm(decl):
    return {"name": decl["name"], "aliases": [a.strip() for a in decl.get("aliases", [])],
            "summary": str(decl.get("summary") or ""), "params": [dict(p) for p in decl.get("params", [])],
            "steps": [{"run": s["run"], "with": dict(s.get("with") or {}), "label": str(s.get("label") or "")}
                      for s in decl["steps"]],
            "level": decl.get("level", "confirm"), "projects": list(decl.get("projects", ["*"]))}


def _read_dir(folder, origin):
    out = []
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return out
    for n in names:
        decl = store.load_json(os.path.join(folder, n), None)
        err = problem(decl)
        if err:
            extend.note_error(f"opcatalog:{origin}/{n}", ValueError(err))
            continue
        out.append(dict(_norm(decl), origin=origin))
    return out


def load_all():
    """全部合规的声明。数据目录里的盖过同名的样例。"""
    by_name = {d["name"]: d for d in _read_dir(TEMPLATE_DIR, "template")}
    by_name.update({d["name"]: d for d in _read_dir(store.path(DIR_NAME), "data")})
    return sorted(by_name.values(), key=lambda d: d["name"])


def get(name):
    return next((d for d in load_all() if d["name"] == name), None)


def fits(decl, project):
    return "*" in decl["projects"] or (bool(project) and project in decl["projects"])


def match(text, project):
    """按名字和别的叫法匹配：整句里出现就算，不分大小写；命中多个取叫法最长的。返回 (声明, 命中的叫法)。"""
    low, best = str(text or "").lower(), (None, "")
    for d in load_all():
        if not fits(d, project):
            continue
        for word in [d["name"]] + d["aliases"]:
            if word.lower() in low and len(word) > len(best[1]):
                best = (d, word)
    return best


def choices(param, project):
    """参数可以选哪些值。没有来源的返回 None（随便填）。"""
    src = param.get("from") or ""
    if not src:
        return None
    key = src[len(FROM_PREFIX):]
    if not conf.defined(key):
        return []
    v = conf.get(key, project=project)
    if isinstance(v, dict):
        return [str(k) for k in v]
    if isinstance(v, list):
        return [str(x) for x in v if isinstance(x, (str, int, float))]
    return []


def resolve(decl, project, given):
    """把给出的参数对到声明上。返回 (ok, 参数表, 缺的参数名清单)。
    有来源的参数只能取来源里有的值（不分大小写地对上）；只有一个可选时自动填；值不合规的当作没给。"""
    given = given if isinstance(given, dict) else {}
    out, missing = {}, []
    for p in decl["params"]:
        name, v = p["name"], given.get(p["name"])
        if not isinstance(v, (str, int, float)) or isinstance(v, bool) or str(v).strip() == "" or len(str(v)) > VALUE_LEN:
            v = None
        v = None if v is None else str(v).strip()
        opts = choices(p, project)
        if opts is not None:
            hit = next((o for o in opts if v is not None and o.lower() == v.lower()), None)
            v = hit if hit is not None else (opts[0] if v is None and len(opts) == 1 else None)
        elif v is None and str(p.get("default") or "") != "":
            v = str(p["default"])
        if v is None:
            if p.get("required", True) or opts is not None:
                missing.append(name)
            else:
                out[name] = ""
        else:
            out[name] = v
    return not missing, out, missing


def _fill(v, params):
    if isinstance(v, str):
        return _HOLE.sub(lambda m: str(params.get(m.group(1), "")), v)
    if isinstance(v, dict):
        return {k: _fill(x, params) for k, x in v.items()}
    if isinstance(v, list):
        return [_fill(x, params) for x in v]
    return v


def render(decl, params):
    """把参数填进步骤，返回 [{run, with, label}]。参数的值只当文字填进去，不会再被当成占位符展开。"""
    return [{"run": s["run"], "with": _fill(s["with"], params), "label": _fill(s["label"], params) or s["run"]}
            for s in decl["steps"]]


def level_for(decl, project):
    """这个操作在这个项目里的档位。声明是「开始前确认一次」、并且在这个项目里已经升为自动的：自动。
    声明是「每一步都确认」的不受影响；执行器里永远确认的那几条也不受影响。"""
    lv = decl.get("level", "confirm")
    if lv == "confirm" and project:
        if decl["name"] in [str(x) for x in (conf.get("ops.auto", project=project) or [])]:
            return "auto"
    return lv


def save(decl):
    """把一份声明存进数据目录。档位强制为「开始前确认一次」；不能和已有的重名或者抢已有的叫法。返回 (ok, msg)。"""
    err = problem(decl)
    if err:
        return False, err
    d = dict(_norm(decl), level="confirm")
    taken = {}
    for old in load_all():
        for w in [old["name"]] + old["aliases"]:
            taken[w.lower()] = old["name"]
    for w in [d["name"]] + d["aliases"]:
        if w.lower() in taken:
            return False, f"「{w}」已经是标准操作「{taken[w.lower()]}」的名字或叫法"
    if store.safe_name(d["name"]) != d["name"]:
        return False, "名字里不能有路径符号"
    store.save_json(store.path(DIR_NAME, d["name"] + ".json"), d)
    return True, "已存进操作目录"


def describe(project):
    """给页面和模型看的目录：名字、说明、参数和可选的值。不含步骤里的细节。"""
    out = []
    for d in load_all():
        if not fits(d, project):
            continue
        lv = level_for(d, project)
        out.append({"name": d["name"], "aliases": d["aliases"], "summary": d["summary"], "level": lv,
                    "level_name": LEVEL_NAMES[lv], "origin": d["origin"], "upgraded": lv != d["level"],
                    "steps": [_HOLE.sub("…", s["label"]) or s["run"] for s in d["steps"]],
                    "params": [{"name": p["name"], "label": str(p.get("label") or p["name"]),
                                "choices": choices(p, project)} for p in d["params"]]})
    return out
