"""生成的页面：对话里扫描以后保留下来的一页，左侧多一个标签。默认只能看；打开「允许触发」以后，
登记过的任务旁边有触发按钮。

- 页面上的按钮不直接调来源。点按钮等于用操作目录里的一个标准操作开始一次运行：这里只把运行记录建到预览，
  确认、执行都走运行器已有的那一套，它的确认规则（发布类每次确认、只认档案里登记的任务和参数）原样生效。

- 一个页面是一份声明（数据，不含代码），存在数据目录 pages/<编号>.json。仓库里不放任何页面。
- 声明里存对象清单和要画哪几块；对象现在的状态不存，每次打开页面时现取。
- 块的种类、列的种类写死在这里，声明只能按名字选；不认识的不合规。每个对象和链接的地址必须属于这个来源配置的
  那台服务器。不合规的声明不保存，读出来不合规的不交给页面。
- 对象的所属项目先自动归：地址已经登记在某个项目的档案里，归那个项目；名字或所在路径里出现某个登记过的项目的名字
  或别名，归那个项目；都对不上留在全局。不用模型。使用者改过的，以后重新扫描不覆盖。
- 这里的接口都是使用者在自己的页面上直接点的，只改页面自己的声明，不改档案，不向来源发写请求。
"""
import copy
import hashlib
import html as _html
import os
import re
from html.parser import HTMLParser
import secrets
import time

import command
import conf
import connect
import extend
import opcatalog
import runner
import store

OFF_MSG = "页面没有开启"
DIR_NAME = "pages"
BLOCKS = ("summary", "objects", "links", "note", "actions", "form", "custom")
ONCE = ("actions", "form", "custom")              # 这两种块各自最多一个。actions：登记过的对象旁边有触发按钮；form：触发前可以改参数
JOB_KIND_NAMES = {"daily": "日常", "release": "发布", "submit": "提审"}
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
conf.define("pages.custom_enabled", False, scope="personal", label="生成的页面：助手写的界面",
            help="开着时，页面里可以有一块由助手现场写的界面。它只有结构和样式，不带脚本，放在隔离的框里，联不了网，里面没有能点的东西。")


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


def make(scan, title, icon="", select=None, group_by="project", note="", chat_id="", now=None, actions=False):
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
    if actions:
        blocks += [{"type": "actions"}, {"type": "form"}]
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
    kinds = [b.get("type") if isinstance(b, dict) else None for b in blocks]
    for t in ONCE:
        if kinds.count(t) > 1:
            return f"「{t}」这种块只能有一个"
    if "form" in kinds and "actions" not in kinds:
        return "有参数表单就得有触发按钮：form 块不能单独出现"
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
        elif t == "custom":
            why = custom_problem(b.get("html"))
            if why:
                return "助手写的界面不合规：" + why
            h = b.get("height", CUSTOM_HEIGHT[0])
            if not isinstance(h, int) or isinstance(h, bool) or not CUSTOM_HEIGHT[0] <= h <= CUSTOM_HEIGHT[1]:
                return f"助手写的界面的高度要在 {CUSTOM_HEIGHT[0]} 到 {CUSTOM_HEIGHT[1]} 之间"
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


# ---------- 助手写的界面（第一档：只有结构和样式，不带脚本）----------
#
# 这一块的内容是别人可以借助手的手写进来的东西，所以不靠「看它写了什么」来保证安全：页面把它放进不给任何权限的
# 沙箱框里（脚本不运行、够不到外面的页面），框里的文档自带策略（不许联网、不许加载外面的任何东西）。
# 这里的检查是第二道：只许用排版的标签和属性，不许出现任何地址。数据由后台填，填进去之前一律转义。

CUSTOM_MAX, CUSTOM_HEIGHT = 20000, (120, 900)
CUSTOM_TAGS = frozenset("div span p h1 h2 h3 h4 ul ol li table thead tbody tr th td b i strong em small br hr style section "
                        "header footer code pre".split())
CUSTOM_ATTRS = frozenset(("class", "style", "title", "colspan", "rowspan"))
CUSTOM_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
CUSTOM_THEME_MARK = "<!--panel-colors-->"        # 页面把面板当前的文字颜色填到这里，框里的字才跟着主题走
CUSTOM_STATE = {"success": "成功", "failure": "失败", "unstable": "不稳定", "aborted": "已中止", "running": "进行中",
                "never": "还没有构建过", "": "还不知道"}
_ADDR = re.compile(r"url\s*\(|@import|expression\s*\(|javascript:|https?:|//", re.I)
_ARGS = r'((?:\s+[a-z_]+="[^"{}]*")*)'
_EACH = re.compile(r"\{\{#each objects" + _ARGS + r"\s*\}\}(.*?)\{\{/each\}\}", re.S)
_IF = re.compile(r'\{\{#if\s+([a-z_]+)="([^"{}]*)"\s*\}\}(.*?)\{\{/if\}\}', re.S)
_VAR = re.compile(r"\{\{\s*([a-z_]+)" + _ARGS + r"\s*\}\}")
_ARG = re.compile(r'([a-z_]+)="([^"{}]*)"')
ROW_FIELDS = ("name", "path", "project", "state", "state_code", "number", "when")
TOP_FIELDS = ("title", "count")


class _Unknown(ValueError):
    pass


def _rows(decl, states):
    out = []
    for o in decl["objects"]:
        if o.get("hidden"):
            continue
        s = (states or {}).get(o["id"]) or {}
        code = "" if "error" in s else "running" if s.get("building") else str(s.get("result") or "")
        out.append({"name": o["name"], "path": o.get("path") or "顶层", "project": o.get("project") or "全局",
                    "state": CUSTOM_STATE.get(code, code), "state_code": code or "unknown",
                    "number": str(s.get("number") or ""), "when": str(s.get("when") or "")})
    return out


def _match(row, args):
    for k, v in _ARG.findall(args or ""):
        if k == "state":                         # 状态可以写中文名，也可以写代号
            if v not in (row["state"], row["state_code"]):
                return False
        elif k not in row:
            raise _Unknown("{{… " + k + "=…}}")
        elif row[k] != v:
            return False
    return True


def _fill(text, decl, rows):
    """把模板里的写法换成数据。数据填进去之前一律转义。遇到不认识的写法抛 _Unknown。"""
    def each(m):
        out = []
        for row in rows:
            if not _match(row, m.group(1)):
                continue
            body = _IF.sub(lambda i: i.group(3) if _match(row, f'{i.group(1)}="{i.group(2)}"') else "", m.group(2))
            out.append(_VAR.sub(lambda v: _row_var(v, row), body))
        return "".join(out)

    def _row_var(v, row):
        if v.group(1) not in ROW_FIELDS or v.group(2).strip():
            raise _Unknown(v.group(0))
        return _html.escape(row[v.group(1)])

    def top(v):
        if v.group(1) == "title" and not v.group(2).strip():
            return _html.escape(decl.get("title") or "")
        if v.group(1) == "count":
            return str(len([r for r in rows if _match(r, v.group(2))]))
        raise _Unknown(v.group(0))

    out = _VAR.sub(top, _EACH.sub(each, text))
    if "{{" in out or "}}" in out:
        raise _Unknown(out[out.find("{{") if "{{" in out else out.find("}}"):][:40])
    return out


class _Checker(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.bad, self.in_style = "", False

    def handle_starttag(self, tag, attrs):
        if tag not in CUSTOM_TAGS:
            self.bad = self.bad or f"不能用 <{tag}>"
        for k, v in attrs:
            if k not in CUSTOM_ATTRS:
                self.bad = self.bad or f"不能用属性 {k}"
            elif v and _ADDR.search(v):
                self.bad = self.bad or "不许引用任何地址"
        self.in_style = tag == "style"

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        self.in_style = False

    def handle_data(self, data):
        if self.in_style and _ADDR.search(data):
            self.bad = self.bad or "不许引用任何地址"

    def handle_decl(self, decl):
        self.bad = self.bad or "不能用文档声明"

    def handle_pi(self, data):
        self.bad = self.bad or "不能用处理指令"


def custom_problem(text):
    """助手写的界面合不合规。合规返回空串。"""
    if not isinstance(text, str) or not text.strip():
        return "要有内容"
    if len(text) > CUSTOM_MAX:
        return f"太长，最多 {CUSTOM_MAX} 个字"
    sample = [dict({k: "x" for k in ROW_FIELDS}, state_code="success")]
    try:
        filled = _fill(text, {"title": "x"}, sample)
    except _Unknown as ex:
        return "有不认识的写法：" + str(ex)[:60]
    chk = _Checker()
    try:
        chk.feed(filled)
        chk.close()
    except Exception:
        return "结构不完整"
    return chk.bad


def render_custom(decl, states):
    block = next((b for b in decl.get("blocks") or [] if b.get("type") == "custom"), None)
    return _fill(block["html"], decl, _rows(decl, states)) if block else ""


def custom_document(decl, states):
    """放进沙箱框的整份文档：先是策略，再是一份很小的底样式，最后是填好数据的内容。"""
    return ("<!doctype html><html><head><meta charset=\"utf-8\">"
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"{CUSTOM_CSP}\">"
            "<style>body{margin:0;padding:8px;font:13px/1.55 system-ui,sans-serif;color:#d9dee7;background:transparent}"
            "table{border-collapse:collapse}td,th{padding:3px 8px;text-align:left}</style>" + CUSTOM_THEME_MARK + "</head><body>"
            + render_custom(decl, states) + "</body></html>")


def _custom_payload(decl, states):
    block = next((b for b in decl.get("blocks") or [] if b.get("type") == "custom"), None)
    if not block:
        return None
    if not conf.get("pages.custom_enabled"):
        return {"off": True}
    try:
        return {"doc": custom_document(decl, states), "height": block.get("height") or CUSTOM_HEIGHT[0], "mark": CUSTOM_THEME_MARK,
                "sum": hashlib.sha1(block["html"].encode("utf-8")).hexdigest()[:8]}
    except Exception as ex:
        extend.note_error("pages:custom", ex)
        return {"off": True}


def set_custom(pid, text, height=None):
    """放进、换掉或者拿掉（给空的）页面里助手写的那一块。返回 (成不成, 原因)。"""
    if not conf.get("pages.custom_enabled"):
        return False, "助手写的界面没有开启"
    decl = get(pid)
    if not decl:
        return False, "没有这个页面"
    decl["blocks"] = [b for b in decl["blocks"] if b.get("type") != "custom"]
    if str(text or "").strip():
        decl["blocks"].append({"type": "custom", "html": text, "height": height or 320})
    ok, msg = save(decl)
    return ok, "" if ok else msg


def drop_custom(pid):
    """拿掉页面里助手写的那一块。开关关着也能拿掉。"""
    decl = get(pid)
    if not decl:
        return False, "没有这个页面"
    decl["blocks"] = [b for b in decl["blocks"] if b.get("type") != "custom"]
    ok, msg = save(decl)
    return ok, "" if ok else msg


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


# ---------- 触发：能不能、表单、开始一次运行 ----------

def has_block(decl, kind):
    return any(isinstance(b, dict) and b.get("type") == kind for b in decl.get("blocks") or [])


def set_actions(pid, on):
    """打开或关掉这个页面上的触发按钮（就是加上或去掉 actions、form 两块）。返回 (声明, 原因)。"""
    decl = get(pid)
    if not decl:
        return None, "没有这个页面"
    decl["blocks"] = [b for b in decl["blocks"] if b.get("type") not in ONCE]
    if on:
        decl["blocks"] += [{"type": "actions"}, {"type": "form"}]
    ok, msg = save(decl)
    return (decl, "") if ok else (None, msg)


def _source(decl):
    src = connect.SOURCES.get(decl["source"]["kind"]) or {}
    arch = src.get("archive") or {}
    try:
        acts = src["actions"]() if callable(src.get("actions")) else []
    except Exception as ex:
        extend.note_error("pages:actions", ex)
        acts = []
    return arch, str((acts[0] if acts else {}).get("executor") or "")


def find_op(project, arch, executor):
    """触发用哪个标准操作：第一步的执行器是这个来源的触发动作，并且只有一个参数、它的来源是档案里的那张表。
    按长相找，不认名字；有不止一个时取名字排在最前面的。"""
    if not arch.get("key") or not executor:
        return None
    want = opcatalog.FROM_PREFIX + arch["key"]
    for d in opcatalog.load_all():                       # 已经按名字排好
        if opcatalog.fits(d, project) and d["steps"][0]["run"] == executor and len(d["params"]) == 1 \
                and d["params"][0].get("from") == want:
            return d
    return None


def _form(entry):
    """表单项：档案里这个任务的每个参数。类型取参数定义里的；没有定义的按默认值猜；改不了的不放进表单。"""
    defs = entry.get("param_defs") if isinstance(entry.get("param_defs"), dict) else {}
    out = []
    for name, default in (entry.get("params") or {}).items():
        d = defs.get(name) if isinstance(defs.get(name), dict) else None
        kind = d.get("type") if d else ("bool" if isinstance(default, bool) else "text")
        if kind not in ("text", "bool", "choice"):
            continue
        out.append({"name": name, "type": kind, "default": default, "choices": [str(c) for c in (d or {}).get("choices") or []],
                    "defined": bool(d)})
    return out


def _open_runs(op_name):
    """还没结束的运行：{(项目, 档案里的叫法): 运行记录}。从指令页开始的也算。"""
    out = {}
    for r in runner.list_all():
        if r["status"] in runner.FINAL or r.get("op") != op_name:
            continue
        for p in r.get("params") or []:
            for v in (p or {}).values():
                out.setdefault((r["project"], str(v)), r)
    return out


def actions(decl):
    """每个对象现在能不能触发：{对象标识: {can, why, register, job, kind, confirm, form, run}}。"""
    arch, executor = _source(decl)
    cmd_on = command.enabled()
    with_form = has_block(decl, "form")
    out, cache = {}, {}
    for o in decl["objects"]:
        info = {"can": False, "why": "", "register": False, "job": "", "kind": "", "confirm": False, "form": [], "run": None}
        out[o["id"]] = info
        project = o.get("project") or ""
        if not cmd_on:
            info["why"] = "指令没有开启"
        elif o.get("gone"):
            info["why"] = "来源里已经没有这个任务"
        elif not project:
            info["why"] = "留在全局的对象不能触发，先改所属项目"
        elif not arch.get("key"):
            info["why"] = "这种来源的对象不能触发"
        else:
            if project not in cache:
                jobs = conf.get(arch["key"], project=project) or {}
                op = find_op(project, arch, executor)
                cache[project] = (jobs, {str(j.get("url") or "").rstrip("/"): n for n, j in jobs.items() if isinstance(j, dict)}, op,
                                  _open_runs(op["name"]) if op else {})
            jobs, by_url, op, runs = cache[project]
            name = by_url.get(o["url"].rstrip("/"))
            if not name:
                info.update(why="还没有登记到这个项目的档案", register=True)
                continue
            entry = jobs[name]
            kind = str(entry.get("kind") or "")
            info.update(job=name, kind=JOB_KIND_NAMES.get(kind, "没有填，按发布类对待"), confirm=kind != runner.SAFE_JOB_KIND,
                        form=_form(entry) if with_form else [])
            if not op:
                info["why"] = "操作目录里没有触发构建的操作"
            elif (project, name) in runs:
                info.update(why="这个任务有一次运行还没有结束", run=runner.view(runs[(project, name)]))
            else:
                info["can"] = True
    return out


def start_run(pid, object_id, params=None):
    """从页面上开始一次运行：只建到预览，不确认、不执行。返回 (运行记录, 不能开始的原因)。"""
    if not command.enabled():
        return None, command.OFF_MSG
    decl = get(pid)
    if not decl:
        return None, "没有这个页面"
    if not has_block(decl, "actions"):
        return None, "这个页面没有打开「允许触发」"
    o = next((x for x in decl["objects"] if x["id"] == object_id), None)
    if not o:
        return None, "页面里没有这个对象"
    info = actions(decl)[o["id"]]
    if not info["can"]:
        return None, info["why"] or "现在不能触发"
    chosen = {}
    if has_block(decl, "form") and isinstance(params, dict) and params:
        form = {f["name"]: f for f in info["form"]}
        unknown = sorted(str(k) for k in params if k not in form)
        if unknown:
            return None, "这些参数不能在这里改：" + "、".join(unknown)[:120]
        for name, value in params.items():
            f = form[name]
            if value == f["default"]:
                continue
            why = runner.param_problem({"type": f["type"], "choices": f["choices"]}, value) if f["defined"] else \
                ("" if isinstance(value, (bool, int, float)) or (isinstance(value, str) and len(value) <= runner.PARAM_TEXT_MAX)
                 else f"要填是否、数字或文字，最多 {runner.PARAM_TEXT_MAX} 个字")
            if why:
                return None, f"参数「{name}」{why}"
            chosen[name] = value
    arch, executor = _source(decl)
    op = find_op(o["project"], arch, executor)
    rec = runner.create(o["project"], [(op, {op["params"][0]["name"]: info["job"]})], f"页面「{decl['title']}」：{o['name']}",
                        step_with={executor: {"params": chosen}} if chosen else None, src="button")
    return runner.view(rec), ""


def register_object(pid, object_id, kind=""):
    """使用者在页面上把一个对象登记进它所属项目的档案。规则和对话里的「登记到档案」一样：叫法用任务的名字，
    已经有同样的叫法或同样的地址就不登记；性质不填就是最严的一档。返回 (成不成, 原因)。"""
    decl = get(pid)
    if not decl:
        return False, "没有这个页面"
    o = next((x for x in decl["objects"] if x["id"] == object_id), None)
    if not o:
        return False, "页面里没有这个对象"
    arch, _ = _source(decl)
    if not arch.get("key"):
        return False, "这种来源的对象不能登记到档案"
    project = o.get("project") or ""
    if not project:
        return False, "留在全局的对象不能登记，先改所属项目"
    if kind and kind not in (arch.get("kinds") or ()):
        return False, "性质只能是：" + "、".join(arch.get("kinds") or ())
    current = conf.get(arch["key"], project=project) or {}
    if o["name"] in current:
        return False, f"档案里已经有叫「{o['name']}」的一项，没有登记"
    same = next((n for n, j in current.items() if isinstance(j, dict) and str(j.get("url") or "").rstrip("/") == o["url"].rstrip("/")), None)
    if same:
        return False, f"这个任务已经登记过，叫法是「{same}」"
    merged = dict(current)
    merged[o["name"]] = arch["entry"](o, kind)
    ok, msg = conf.put("project", arch["key"], merged, project, by="button")
    return ok, "已登记" if ok else msg


# ---------- 接口 ----------

def _off():
    return 200, {"ok": False, "enabled": False, "msg": OFF_MSG}


def _page(decl, **more):
    return dict({"ok": True, "enabled": True, "page": decl, "origin": connect.origin(decl["source"]["kind"]),
                 "projects": _projects(), "connect": connect.enabled(), "custom": _custom_payload(decl, {})}, **more)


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
    return 200, {"ok": r["ok"], "enabled": True, "msg": r["msg"], "states": r["states"], "ts": r["ts"],
                 "custom": _custom_payload(decl, r["states"])}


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


@extend.route("POST", "/api/x/pages/custom_drop")
def api_custom_drop(query, body):
    """只能拿掉。放进去和换掉只走对话里的卡片。"""
    if not enabled():
        return _off()
    ok, msg = drop_custom(str(body.get("id") or ""))
    decl = get(str(body.get("id") or ""))
    return 200, (_page(decl) if ok and decl else {"ok": False, "enabled": True, "msg": msg})


@extend.route("GET", "/api/x/pages/actions")
def api_actions(query, body):
    if not enabled():
        return _off()
    decl = get(str(query.get("id") or ""))
    if not decl:
        return _no()
    allowed = has_block(decl, "actions")
    return 200, {"ok": True, "enabled": True, "command": command.enabled(), "allowed": allowed, "form": has_block(decl, "form"),
                 "kinds": JOB_KIND_NAMES, "objects": actions(decl) if allowed else {}}


@extend.route("POST", "/api/x/pages/allow")
def api_allow(query, body):
    if not enabled():
        return _off()
    decl, msg = set_actions(str(body.get("id") or ""), bool(body.get("on")))
    return 200, (_page(decl) if decl else {"ok": False, "enabled": True, "msg": msg})


@extend.route("POST", "/api/x/pages/run")
def api_run(query, body):
    if not enabled():
        return _off()
    run, msg = start_run(str(body.get("id") or ""), str(body.get("object") or ""), body.get("params"))
    return 200, {"ok": bool(run), "enabled": True, "msg": msg, "run": run}


@extend.route("POST", "/api/x/pages/register")
def api_register(query, body):
    if not enabled():
        return _off()
    ok, msg = register_object(str(body.get("id") or ""), str(body.get("object") or ""), str(body.get("kind") or ""))
    return 200, {"ok": ok, "enabled": True, "msg": msg}
