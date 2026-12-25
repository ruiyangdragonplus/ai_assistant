"""来源接入：构建系统这一种。列出文件夹里的构建任务和它们的参数定义，读最近一次构建的结果。

- 只读。取数只有一个函数：给地址，拿回解析好的内容。这个模块里没有别的地方碰网络，也没有办法发写请求。
- 地址和凭证沿用 jenkins.py 的配置；这里不出现任何具体的地址、任务名、项目名。
- 构建系统返回的地址不用：它用的是自己配置的对外地址，可能和本机配置的不是同一个写法。
  每个对象的地址由「上一级的地址 + 名字」拼出来，所以一定属于配置的那一台。
- 没给文件夹时只看最顶上一层（一个请求），不会一上来把整个系统扫一遍。
"""
import hashlib
import re
import time
import urllib.parse

import conf
import connect

KIND = "jenkins"
FOLDER_MAX, FOLDER_LEN, MATCH_LEN = 10, 200, 60
PARAM_MAX, CHOICE_MAX, NAME_LEN = 40, 50, 120
_BAD_PATH = re.compile(r"\.\.|[?#\\\x00-\x1f]|//")
TREE_SCAN = "jobs[name,_class,property[parameterDefinitions[name,type,defaultParameterValue[value],choices]]]"
TREE_STATE = "jobs[name,lastBuild[number,result,building,timestamp]]"
PARAM_TYPES = {"StringParameterDefinition": "text", "TextParameterDefinition": "text", "BooleanParameterDefinition": "bool",
               "ChoiceParameterDefinition": "choice"}
RESULTS = {"SUCCESS": "success", "FAILURE": "failure", "UNSTABLE": "unstable", "ABORTED": "aborted", "NOT_BUILT": "never"}
JOB_KINDS = ("daily", "release", "submit")
ARCHIVE_KEY = "jenkins.jobs"


# ---------- 取数 ----------

def _default_get(url):
    import jenkins
    return jenkins.call(url, timeout=conf.get("connect.timeout_s"))


def _get(deps):
    fn = (deps or {}).get("jenkins_get")
    return fn if callable(fn) else _default_get


def _base(deps):
    given = (deps or {}).get("jenkins_base")
    if given:
        return str(given).rstrip("/")
    import jenkins
    return str(jenkins.cfg()["url"]).rstrip("/")


def _url(base, path):
    return base + "".join("/job/" + urllib.parse.quote(seg, safe="") for seg in path.split("/") if seg)


def _api(base, path, tree):
    return _url(base, path) + "/api/json?tree=" + urllib.parse.quote(tree, safe="[],")


def _why(ex):
    code = getattr(ex, "code", None)
    return f"HTTP {code}" if isinstance(code, int) else type(ex).__name__


# ---------- 范围 ----------

def clean_scope(scope):
    """把范围归整成 {"folders": [路径…], "match": 小写的包含词}。不合规时返回 (None, 原因)。"""
    if scope is None:
        scope = {}
    if not isinstance(scope, dict):
        return None, "范围要写成：文件夹路径和名字里包含的字"
    folders = scope.get("folders") or []
    if isinstance(folders, str):
        folders = [folders]
    if not isinstance(folders, list):
        return None, "文件夹要写成一组路径"
    out = []
    for f in folders:
        if not isinstance(f, str):
            return None, "文件夹路径要是文字"
        f = f.strip().strip("/").strip()
        if not f:
            continue
        if len(f) > FOLDER_LEN or _BAD_PATH.search(f):
            return None, "文件夹路径里不能有 ..、问号、井号、反斜杠，也不能太长：" + f[:40]
        if f not in out:
            out.append(f)
    if len(out) > FOLDER_MAX:
        return None, f"一次最多扫 {FOLDER_MAX} 个文件夹"
    match = scope.get("match") or ""
    if not isinstance(match, str) or len(match.strip()) > MATCH_LEN:
        return None, f"名字里包含的字要是文字，最多 {MATCH_LEN} 个字"
    return {"folders": out, "match": match.strip().lower()}, ""


# ---------- 列对象 ----------

def _is_container(entry):
    cls = str(entry.get("_class") or "").lower()
    return "folder" in cls or "multibranch" in cls


def _params(entry):
    out = []
    for prop in entry.get("property") or []:
        for d in (prop.get("parameterDefinitions") if isinstance(prop, dict) else None) or []:
            if not isinstance(d, dict) or not str(d.get("name") or "").strip():
                continue
            kind = PARAM_TYPES.get(str(d.get("type") or ""), "other")
            default = (d.get("defaultParameterValue") or {}).get("value") if isinstance(d.get("defaultParameterValue"), dict) else None
            if not isinstance(default, (bool, int, float, str)):
                default = ""
            choices = [str(c)[:NAME_LEN] for c in d.get("choices") or []][:CHOICE_MAX] if kind == "choice" else []
            out.append({"name": str(d["name"]).strip()[:NAME_LEN], "type": kind,
                        "default": default[:NAME_LEN] if isinstance(default, str) else default, "choices": choices})
    return out[:PARAM_MAX]


def _oid(path):
    return "j" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:10]


def scan(scope, limits, deps):
    scope, err = clean_scope(scope)
    if err:
        return {"ok": False, "msg": err}
    try:
        base = _base(deps)
    except Exception:
        return {"ok": False, "msg": "构建系统还没有配置访问凭证，扫不了"}
    get = _get(deps)
    top_only = not scope["folders"]
    max_depth = 1 if top_only else int(limits["max_depth"])
    queue = [(f, 1) for f in scope["folders"]] or [("", 1)]
    objects, folders, notes, truncated, sent, got_any, deeper = [], [], [], "", 0, False, 0
    while queue and not truncated:
        path, depth = queue.pop(0)
        if sent >= int(limits["max_requests"]):
            truncated = f"请求数到了上限（{limits['max_requests']} 个），后面的文件夹没有看"
            break
        sent += 1
        try:
            page = get(_api(base, path, TREE_SCAN))
        except Exception as ex:
            notes.append(f"「{path or '顶层'}」取不到：{_why(ex)}")
            continue
        got_any = True
        for e in (page.get("jobs") if isinstance(page, dict) else None) or []:
            name = str(e.get("name") or "").strip() if isinstance(e, dict) else ""
            if not name or len(name) > NAME_LEN or "/" in name or _BAD_PATH.search(name):
                continue
            child = f"{path}/{name}" if path else name
            if _is_container(e):
                if top_only:
                    folders.append(name)
                elif depth < max_depth:
                    queue.append((child, depth + 1))
                else:
                    deeper += 1
                    if deeper <= 5:
                        notes.append(f"「{child}」下面还有更深的层，没有往下找")
                continue
            if scope["match"] and scope["match"] not in name.lower():
                continue
            if len(objects) >= int(limits["max_objects"]):
                truncated = f"对象数到了上限（{limits['max_objects']} 个），后面的没有收"
                break
            objects.append({"id": _oid(child), "name": name, "path": path, "url": _url(base, child), "params": _params(e)})
    if not got_any:
        return {"ok": False, "msg": "构建系统取不到：" + ("；".join(notes)[:200] or "没有发出请求")}
    return {"ok": True, "scope": scope, "objects": objects, "folders": folders, "truncated": truncated, "notes": notes}


# ---------- 读状态 ----------

def _when(ms):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ms) / 1000.0)) if ms else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def state(objects, limits, deps):
    try:
        base = _base(deps)
    except Exception:
        return {o["id"]: {"error": "构建系统还没有配置访问凭证"} for o in objects}
    get = _get(deps)
    groups = {}
    for o in objects:
        groups.setdefault(str(o.get("path") or ""), []).append(o)
    out, sent = {}, 0
    for path, objs in groups.items():
        if sent >= int(limits["max_requests"]):
            out.update({o["id"]: {"error": "这一次的请求数到了上限，没有取"} for o in objs})
            continue
        sent += 1
        try:
            page = get(_api(base, path, TREE_STATE))
        except Exception as ex:
            out.update({o["id"]: {"error": "取不到：" + _why(ex)} for o in objs})
            continue
        jobs = {str(e.get("name")): e for e in (page.get("jobs") if isinstance(page, dict) else None) or [] if isinstance(e, dict)}
        for o in objs:
            e = jobs.get(str(o.get("name")))
            if e is None:
                out[o["id"]] = {"error": "来源里没有找到这个任务"}
                continue
            last = e.get("lastBuild") if isinstance(e.get("lastBuild"), dict) else None
            if not last:
                out[o["id"]] = {"result": "never"}
                continue
            building = bool(last.get("building"))
            raw = str(last.get("result") or "")
            number = last.get("number") if isinstance(last.get("number"), int) else 0
            out[o["id"]] = {"number": number, "building": building, "when": _when(last.get("timestamp")),
                            "result": "running" if building else RESULTS.get(raw, raw.lower() or "unknown"),
                            "url": f"{_url(base, (path + '/' if path else '') + str(o.get('name')))}/{number}/" if number else ""}
    return out


# ---------- 自带的动作、登记到档案 ----------

def actions():
    """这种来源的对象自带什么动作。这一版只是写在这里，没有地方用；页面上的按钮是下一版的事。"""
    return [{"name": "build", "label": "触发构建", "executor": "jenkins_build"}]


def _entry(obj, kind):
    """把一个扫到的任务变成档案里构建任务表的一项。性质没给就不写：没写的按发布类对待，每次都要确认。"""
    params = obj.get("params") or []
    entry = {"url": obj["url"], "params": {p["name"]: p["default"] for p in params}}
    if params:                           # 参数的类型和可选项一并存下：页面上的表单按它给控件，运行器按它检查值
        entry["param_defs"] = {p["name"]: {"type": p["type"], "choices": [str(c) for c in p.get("choices") or []]} for p in params}
    if kind in JOB_KINDS:
        entry["kind"] = kind
    return entry


def _registered(projects):
    """档案里已经登记的地址：{地址: (项目, 叫法)}"""
    out = {}
    for p in projects:
        for name, j in (conf.get(ARCHIVE_KEY, project=p) or {}).items():
            if isinstance(j, dict) and j.get("url"):
                out.setdefault(str(j["url"]).rstrip("/"), (p, name))
    return out


def _ready(deps):
    try:
        _base(deps)
        return True, ""
    except Exception:
        return False, "没有配置访问凭证"


connect.register(KIND, "构建系统", scan, state, actions,
                 scope_help="folders：文件夹路径，用斜杠分层，可以给多个；match：任务名里要包含的字。不给文件夹时只看最顶上一层",
                 origin=_base, ready=_ready,
                 archive={"key": ARCHIVE_KEY, "entry": _entry, "urls": _registered, "kinds": JOB_KINDS})
