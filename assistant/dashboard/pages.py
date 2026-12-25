"""生成的页面：对话里扫描以后保留下来的一页，左侧多一个标签。这一版的页面只能看。

- 一个页面是一份声明（数据，不含代码），存在数据目录 pages/<编号>.json。仓库里不放任何页面。
- 声明里存对象清单和要画哪几块；对象现在的状态不存，每次打开页面时现取。
- 块的种类、列的种类写死在这里，声明只能按名字选；不认识的不合规。每个对象和链接的地址必须属于这个来源配置的
  那台服务器。不合规的声明不保存，读出来不合规的不交给页面。
- 对象的所属项目先自动归：地址已经登记在某个项目的档案里，归那个项目；名字或所在路径里出现某个登记过的项目的名字
  或别名，归那个项目；都对不上留在全局。不用模型。使用者改过的，以后重新扫描不覆盖。
- 这里的接口都是使用者在自己的页面上直接点的，只改页面自己的声明，不改档案，不向来源发写请求。
"""
import copy
import os
import re
import secrets
import time

import conf
import connect
import extend
import store

OFF_MSG = "页面没有开启"
DIR_NAME = "pages"
BLOCKS = ("summary", "objects", "links", "note")
COLUMNS = ("name", "state", "when", "link", "path")
DEFAULT_COLUMNS = ["name", "state", "when", "link"]
GROUPS = ("project", "none")
TITLE_MAX, NOTE_MAX, LINKS_MAX, BLOCKS_MAX, TERM_MIN = 20, 500, 20, 8, 2
_ID_RE = re.compile(r"^p\d{8}-\d{6}-[0-9a-f]{4}$")


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


conf.define("pages.enabled", False, scope="personal", label="生成的页面",
            help="开着时，对话里扫描以后可以把结果保留成一个页面，左侧多一个标签。关着时左侧不出现这些标签。")
conf.define("pages.max", 12, scope="personal", check=_between(1, 40), label="生成的页面：最多保留多少个")


def enabled():
    return bool(conf.get("pages.enabled"))


def _projects():
    return [str(p) for p in (extend.CTX.my_projects() or []) if str(p or "").strip()]


# ---------- 自动归类 ----------

def _terms(projects):
    """每个登记过的项目有哪些叫法（名字和别名，小写）"""
    out = {p: {p.lower()} for p in projects}
    for row in extend.CTX.all_projects() or []:
        if isinstance(row, dict) and row.get("name") in out:
            out[row["name"]].update(str(a).lower() for a in row.get("aliases") or [] if str(a or "").strip())
    return out


def classify(objects, kind):
    """给每个对象填所属项目（就地改）。使用者改过的不动。"""
    projects = _projects()
    arch = (connect.SOURCES.get(kind) or {}).get("archive") or {}
    try:
        registered = arch["urls"](projects) if callable(arch.get("urls")) else {}
    except Exception as ex:
        extend.note_error("pages:registered", ex)
        registered = {}
    terms = _terms(projects)
    for o in objects:
        if o.get("project_by") == "user" and (o.get("project") or "") in [""] + projects:
            continue
        hit = registered.get(str(o.get("url") or "").rstrip("/"))
        if hit:
            o["project"], o["project_by"] = hit[0], "auto"
            continue
        text = (str(o.get("name") or "") + " " + str(o.get("path") or "")).lower()
        best = {}                                    # 项目 -> 对上的最长的那个叫法有多长
        for p, words in terms.items():
            n = max((len(w) for w in words if len(w) >= TERM_MIN and w in text), default=0)
            if n:
                best[p] = n
        top = max(best.values(), default=0)
        winners = [p for p, n in best.items() if n == top]
        o["project"], o["project_by"] = (winners[0] if len(winners) == 1 else ""), "auto"
    return objects


# ---------- 声明：生成和校验 ----------

def _pick(objects, select):
    select = select if isinstance(select, dict) else {}
    project, match = str(select.get("project") or ""), str(select.get("match") or "").strip().lower()
    return [o for o in objects if (not project or o.get("project") == project) and (not match or match in str(o.get("name") or "").lower())]


def make(scan, title, icon="", select=None, group_by="project", note="", chat_id="", now=None):
    """从一次存下的扫描结果拼出页面声明。对象来自扫描结果，不来自模型。返回 (声明, 不合规的原因)。"""
    if not isinstance(scan, dict) or not isinstance(scan.get("objects"), list):
        return None, "这次扫描的结果已经不在了"
    select = {"project": str((select or {}).get("project") or ""), "match": str((select or {}).get("match") or "").strip().lower()}
    objects = classify([dict(copy.deepcopy(o), hidden=False) for o in scan["objects"] if isinstance(o, dict)], scan.get("kind"))
    objects = _pick(objects, select)
    if not objects:
        return None, "按这个条件没有挑出任何对象"
    now = now if now is not None else time.time()
    blocks = [{"type": "summary"}, {"type": "objects", "columns": list(DEFAULT_COLUMNS), "group_by": group_by or "project"}]
    if str(note or "").strip():
        blocks.append({"type": "note", "text": str(note).strip()})
    decl = {"id": "p" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2),
            "title": str(title or "").strip(), "icon": str(icon or "").strip(), "source": {"kind": scan.get("kind"), "scope": scan.get("scope") or {}},
            "select": select, "objects": objects, "blocks": blocks, "chat": str(chat_id or ""), "created": now, "updated": now}
    return decl, problem(decl)


def _own(url, origin):
    return isinstance(url, str) and bool(origin) and (url == origin or url.startswith(origin + "/"))


def problem(decl):
    """声明不合规时返回原因，合规返回空串。"""
    if not isinstance(decl, dict):
        return "页面声明要是一个键值表"
    if not isinstance(decl.get("id"), str) or not _ID_RE.match(decl["id"]):
        return "页面的编号不对"
    title = decl.get("title")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= TITLE_MAX:
        return f"标题要有，最多 {TITLE_MAX} 个字"
    if not isinstance(decl.get("icon", ""), str) or len(decl.get("icon") or "") > 1:
        return "图标最多一个字符"
    src = decl.get("source") if isinstance(decl.get("source"), dict) else {}
    kind = src.get("kind")
    if kind not in connect.SOURCES:
        return "不认识的来源：" + str(kind)[:40]
    origin = connect.origin(kind)
    if not origin:
        return "这个来源还没有配置好，页面显示不了"
    projects = _projects()
    objects = decl.get("objects")
    if not isinstance(objects, list):
        return "对象清单不对"
    if len(objects) > conf.get("connect.scan_max_objects"):
        return f"对象太多，最多 {conf.get('connect.scan_max_objects')} 个"
    seen = set()
    for o in objects:
        if not isinstance(o, dict) or not isinstance(o.get("id"), str) or not o["id"] or o["id"] in seen \
                or not isinstance(o.get("name"), str):
            return "对象清单里有一项不对"
        seen.add(o["id"])
        if not _own(o.get("url"), origin):
            return f"对象「{o['name'][:40]}」的地址不属于这个来源"
        if (o.get("project") or "") and o["project"] not in projects:
            return f"对象「{o['name'][:40]}」的所属项目没有登记"
    blocks = decl.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        return "页面里一块都没有"
    if len(blocks) > BLOCKS_MAX:
        return f"块太多，最多 {BLOCKS_MAX} 个"
    for b in blocks:
        t = b.get("type") if isinstance(b, dict) else None
        if t not in BLOCKS:
            return "不认识的块：" + str(t)[:40]
        if t == "objects":
            cols = b.get("columns")
            if not isinstance(cols, list) or not cols or any(c not in COLUMNS for c in cols):
                return "不认识的列。能选的是：" + "、".join(COLUMNS)
            if b.get("group_by", "project") not in GROUPS:
                return "分组只能是按项目或者不分组"
        elif t == "note":
            if not isinstance(b.get("text"), str) or not 1 <= len(b["text"]) <= NOTE_MAX:
                return f"说明要有文字，最多 {NOTE_MAX} 个字"
        elif t == "links":
            items = b.get("items")
            if not isinstance(items, list) or not items:
                return "链接这一块里没有链接"
            if len(items) > LINKS_MAX:
                return f"链接太多，最多 {LINKS_MAX} 个"
            for it in items:
                if not isinstance(it, dict) or not isinstance(it.get("text"), str) or not it["text"].strip():
                    return "链接要有文字"
                if not _own(it.get("url"), origin):
                    return f"链接「{it['text'][:40]}」的地址不属于这个来源"
    return ""


# ---------- 存取 ----------

def _path(pid):
    return store.path(DIR_NAME, pid + ".json")


def _ids():
    try:
        return sorted(n[:-5] for n in os.listdir(store.path(DIR_NAME)) if n.endswith(".json") and _ID_RE.match(n[:-5]))
    except OSError:
        return []


def get(pid):
    """读一个页面。读出来不合规的不交出去（返回 None）。所属项目已经不在登记清单里的对象退回全局。"""
    if not isinstance(pid, str) or not _ID_RE.match(pid):
        return None
    decl = store.load_json(_path(pid), None)
    if not isinstance(decl, dict) or decl.get("id") != pid:
        return None
    projects = _projects()
    for o in decl.get("objects") if isinstance(decl.get("objects"), list) else []:
        if isinstance(o, dict) and (o.get("project") or "") and o["project"] not in projects:
            o["project"], o["project_by"] = "", "auto"
    return None if problem(decl) else decl


def list_all():
    rows = [d for d in (get(pid) for pid in _ids()) if d]
    rows.sort(key=lambda d: (d.get("created") or 0, d["id"]))
    return [{"id": d["id"], "title": d["title"], "icon": d.get("icon") or "", "count": len([o for o in d["objects"] if not o.get("hidden")]),
             "updated": d.get("updated") or 0} for d in rows]


def save(decl):
    why = problem(decl)
    if why:
        return False, why
    if not os.path.isfile(_path(decl["id"])) and len(_ids()) >= conf.get("pages.max"):
        return False, f"页面数到上限了（{conf.get('pages.max')} 个），先删掉不用的再保留"
    decl["updated"] = time.time()
    store.save_json(_path(decl["id"]), decl)
    return True, "已保留"


def full():
    """页面数是不是已经到上限"""
    return len(_ids()) >= conf.get("pages.max")


def delete(pid):
    if not isinstance(pid, str) or not _ID_RE.match(pid) or not os.path.isfile(_path(pid)):
        return False, "没有这个页面"
    try:
        os.remove(_path(pid))
    except OSError as ex:
        return False, f"删不掉：{type(ex).__name__}"
    return True, "已删除"


def set_object(pid, object_id, project=None, hidden=None, remove=False):
    """改页面里一个对象：所属项目、隐藏还是显示；remove 只能删已经标成「来源里没有了」的。返回 (成不成, 原因)。"""
    decl = get(pid)
    if not decl:
        return False, "没有这个页面"
    o = next((x for x in decl["objects"] if x["id"] == object_id), None)
    if not o:
        return False, "页面里没有这个对象"
    if remove:
        if not o.get("gone"):
            return False, "来源里还有这个对象，不能删；不想看可以隐藏"
        decl["objects"].remove(o)
    elif project is not None:
        if not isinstance(project, str) or (project and project not in _projects()):
            return False, "所属项目要是登记过的项目，或者留空表示全局"
        o["project"], o["project_by"] = project, "user"
    elif hidden is not None:
        o["hidden"] = bool(hidden)
    else:
        return False, "没有说要改什么"
    ok, msg = save(decl)
    return ok, "" if ok else msg


# ---------- 重新扫描 ----------

def rescan(pid, deps=None):
    """按页面存的范围再扫一次，和现有的对象清单对比。返回 (新的声明, 说明)；没扫成时声明是 None、页面不变。"""
    decl = get(pid)
    if not decl:
        return None, "没有这个页面"
    kind = decl["source"]["kind"]
    res = connect.scan(kind, decl["source"].get("scope"), deps)
    if not res["ok"]:
        return None, res["msg"]
    s = res["scan"]
    partial = s["truncated"] or next((n for n in s["notes"] if "取不到" in n), "")
    old = {o["id"]: o for o in decl["objects"]}
    fresh = []
    for n in s["objects"]:
        n = dict(copy.deepcopy(n), hidden=False)
        was = old.get(n["id"])
        if was:                                  # 还在的：名字、地址、参数用新的；使用者改过的所属项目和隐藏留着
            n["hidden"] = bool(was.get("hidden"))
            if was.get("project_by") == "user":
                n["project"], n["project_by"] = was.get("project") or "", "user"
        fresh.append(n)
    classify(fresh, kind)
    sel = decl.get("select") if isinstance(decl.get("select"), dict) else {}
    keep = {o["id"] for o in _pick(fresh, sel)} | {o["id"] for o in fresh if o["id"] in old}
    fresh = {o["id"]: o for o in fresh if o["id"] in keep}
    out, gone = [], 0
    for o in decl["objects"]:
        if o["id"] in fresh:
            out.append(fresh[o["id"]])
        else:
            o = {k: v for k, v in o.items() if k != "new"}
            if not partial:                      # 这一次没扫全的话，没扫到不等于不见了
                o["gone"] = True
                gone += 1
            out.append(o)
    room = max(0, conf.get("connect.scan_max_objects") - len(out))
    added = [dict(o, new=True) for i, o in fresh.items() if i not in old][:room]
    decl["objects"] = out + added
    ok, msg = save(decl)
    if not ok:
        return None, msg
    note = f"新出现 {len(added)} 个，不见了 {gone} 个"
    if partial:
        note += f"；这一次没有扫全（{partial}），没扫到的没有标成不见了"
    return decl, note


# ---------- 接口 ----------

def _off():
    return 200, {"ok": False, "enabled": False, "msg": OFF_MSG}


def _page(decl, **more):
    return dict({"ok": True, "enabled": True, "page": decl, "origin": connect.origin(decl["source"]["kind"]),
                 "projects": _projects(), "connect": connect.enabled()}, **more)


def _no():
    return 200, {"ok": False, "enabled": True, "msg": "没有这个页面"}


@extend.route("GET", "/api/x/pages/list")
def api_list(query, body):
    if not enabled():
        return _off()
    return 200, {"ok": True, "enabled": True, "pages": list_all()}


@extend.route("GET", "/api/x/pages/get")
def api_get(query, body):
    if not enabled():
        return _off()
    decl = get(str(query.get("id") or ""))
    return (200, _page(decl)) if decl else _no()


@extend.route("POST", "/api/x/pages/state")
def api_state(query, body):
    if not enabled():
        return _off()
    decl = get(str(body.get("id") or ""))
    if not decl:
        return _no()
    objs = [o for o in decl["objects"] if not o.get("hidden") and not o.get("gone")]
    r = connect.state(decl["source"]["kind"], objs, force=bool(body.get("force")))
    return 200, {"ok": r["ok"], "enabled": True, "msg": r["msg"], "states": r["states"], "ts": r["ts"]}


@extend.route("POST", "/api/x/pages/rescan")
def api_rescan(query, body):
    if not enabled():
        return _off()
    decl, msg = rescan(str(body.get("id") or ""))
    return 200, (_page(decl, msg=msg) if decl else {"ok": False, "enabled": True, "msg": msg})


@extend.route("POST", "/api/x/pages/object")
def api_object(query, body):
    if not enabled():
        return _off()
    pid = str(body.get("id") or "")
    ok, msg = set_object(pid, str(body.get("object") or ""), project=body.get("project") if "project" in body else None,
                         hidden=body.get("hidden") if "hidden" in body else None, remove=bool(body.get("remove")))
    decl = get(pid)
    if not ok or not decl:
        return 200, {"ok": False, "enabled": True, "msg": msg or "没有这个页面"}
    return 200, _page(decl)


@extend.route("POST", "/api/x/pages/delete")
def api_delete(query, body):
    if not enabled():
        return _off()
    ok, msg = delete(str(body.get("id") or ""))
    return 200, {"ok": ok, "enabled": True, "msg": msg}
