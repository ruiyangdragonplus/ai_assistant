"""项目档案：把换项目、换人、换团队会变的东西登记成配置项，并给引擎提供取值的小函数。

- 这里只登记和取值，不含任何具体的名字。初值在团队模板（assistant/templates/team.default.json）里。
- 内置默认留空是有意的：状态名、流转名、目录名这些本身就是「换一个团队会变」的东西，不该留在代码里。
- 取不到值时一律往安全的方向走：集合为空就什么都不匹配，正则为空就永不匹配。
"""
import os
import re
import urllib.error
import urllib.request

import conf
import extend
import store

NEVER = r"(?!)"          # 永不匹配的正则：流转名没配置时用它，避免空正则把所有流转都当成匹配
ENGINES = ("classic", "generic")
ENGINE_NAMES = {"classic": "沿用原来的说明（按游戏引擎工程写的）", "generic": "通用工程"}
STATUS = ("active", "paused")
STATUS_NAMES = {"active": "活跃", "paused": "暂停"}


def _strs(v):
    return None if all(isinstance(x, str) and x.strip() for x in v) else "每一项都要是非空的文字"


def _strs_map(v):
    ok = all(isinstance(k, str) and k.strip() and isinstance(rows, list) and rows
             and all(isinstance(x, str) and x.strip() for x in rows) for k, rows in v.items())
    return None if ok else "每一项要是：名字 → 几条非空的文字"


def _regex(v):
    try:
        re.compile(v)
    except re.error as ex:
        return f"正则写得不对：{ex}"
    return None


def _str_map(v):
    return None if all(isinstance(k, str) and isinstance(x, str) and k.strip() and x.strip() for k, x in v.items()) \
        else "键和值都要是非空的文字"


def _rel_path(v):
    v = v.replace("\\", "/")
    if v.startswith("/") or ":" in v or ".." in v.split("/"):
        return "要填相对主仓库的路径，不能带盘符、开头的斜杠或 .."
    return None


def _roles(v):
    for r in v:
        if not isinstance(r, dict) or not str(r.get("name") or "").strip():
            return "每个角色都要有名称"
        for f in ("projects", "keywords"):
            if not isinstance(r.get(f, []), list) or _strs(r.get(f, [])):
                return "角色的适用项目和识别线索要填文字的清单"
    return None


JOB_KINDS = ("daily", "release", "submit")       # 日常、发布、提审。后两种每次触发都要确认
PARAM_TYPES = ("text", "bool", "choice", "other")  # 构建参数的类型：文字、是否、选项、其他（表单里改不了）
PARAM_CHOICES_MAX = 50


def _jobs(v):
    for name, j in v.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(j, dict):
            return "每项都要是：叫法 → 键值表"
        if not isinstance(j.get("url"), str) or not re.match(r"^https?://\S+$", j["url"]):
            return f"「{name}」要填 http 或 https 开头的任务地址"
        if not isinstance(j.get("params", {}), dict):
            return f"「{name}」的默认参数要填键值表"
        if not isinstance(j.get("kind", ""), str):
            return f"「{name}」的性质要填文字"
        defs = j.get("param_defs")
        if defs is None:                 # 参数定义是可选的：没有它的登记和以前一样
            continue
        if not isinstance(defs, dict):
            return f"「{name}」的参数定义要填键值表"
        for pn, d in defs.items():
            if pn not in (j.get("params") or {}):
                return f"「{name}」的参数定义里有一项默认参数里没有：{pn}"
            if not isinstance(d, dict) or d.get("type") not in PARAM_TYPES:
                return f"「{name}」参数「{pn}」的类型只能是：" + "、".join(PARAM_TYPES)
            ch = d.get("choices", [])
            if not isinstance(ch, list) or len(ch) > PARAM_CHOICES_MAX or not all(isinstance(c, str) for c in ch):
                return f"「{name}」参数「{pn}」的可选项要填文字的清单，最多 {PARAM_CHOICES_MAX} 个"
    return None


def _commands(v):
    for name, c in v.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(c, dict):
            return "每项都要是：叫法 → 键值表"
        argv = c.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            return f"「{name}」的 argv 要填非空的文字清单"
        if not isinstance(c.get("cwd", ""), str) or _rel_path(c.get("cwd", "")):
            return f"「{name}」的 cwd 要填相对主仓库的路径"
        if not isinstance(c.get("writes", True), bool):
            return f"「{name}」的 writes 要填是或否"
    return None


# ---- 团队层 ----
for _k, _label in (("open", "开放"), ("reopened", "重新打开"), ("in_progress", "处理中"), ("resolved", "已解决"),
                   ("done_extra", "除已解决以外、同样算做完的"), ("closed", "已关闭")):
    conf.define("jira.status." + _k, [], scope="team", check=_strs, label=f"Jira 状态名：{_label}",
                help="不分大小写。换一套工作流时改这里。")
conf.define("jira.status.handed_to_qa", [], scope="team", check=_strs, label="Jira 状态名：已经交给测试的",
            help="用来查「我做完、现在在测试手里」的工单。要和 Jira 上的写法完全一样。")
conf.define("jira.bug_types", [], scope="team", check=_strs, label="Jira 里算作缺陷的类型名")
for _k, _label in (("start", "开始处理"), ("reopen", "重新打开"), ("resolve", "解决")):
    conf.define("jira.transition." + _k, "", scope="team", check=_regex, label=f"Jira 流转名的匹配式：{_label}",
                help="正则。按目标状态找不到流转时，用它按流转名找。")
    conf.define(f"jira.transition.{_k}_exclude", "", scope="team", check=_regex, label=f"Jira 流转名的排除式：{_label}",
                help="正则。流转名或目标状态名匹配到它的不选。")
conf.define("jira.notice_chats", [], scope="team", check=_strs, label="工单通知所在的会话",
            help="会话名里含这些字、并且正文带工单链接的消息，算工单系统的通知，不当成新需求。")
conf.define("jira.notice_senders", [], scope="team", check=_strs, label="发工单通知的机器人",
            help="发送者名字里含这些字、并且正文带工单链接的消息，算工单系统的通知，不当成新需求。")
conf.define("feeds.bundle_map", {}, scope="team", check=_str_map, label="包名对应的项目")
conf.define("feeds.service_map", {}, scope="team", check=_str_map, label="服务名对应的项目",
            help="服务名写成小写、去掉分隔符的样子。")
for _k, _label in (("worktree", "在独立工作区里改"), ("inplace", "直接在主仓库里改")):
    conf.define("rules.env." + _k, {}, scope="team", check=_str_map, label=f"任务说明里关于环境和验证的那一段：{_label}",
                help="按工程类型各写一份。")

conf.define("principles.by_role", {}, scope="team", check=_strs_map, label="各工种的分工原则",
            help="工种 → 原则（每条一句）。工种由钉钉职位判定；本人在「我的分工原则」里写了自己的，就不用这里的。")
conf.define("principles.generic", [], scope="team", check=_strs, label="工种未知时的分工原则",
            help="判定不出工种时用这几条，不替人下结论。")

# ---- 个人层 ----
conf.define("principles", [], scope="personal", check=_strs, label="我的分工原则",
            help="每条一句。写进工作画像，研判消息归不归我时会参考。留空就按我的工种取团队里的那一份。")
conf.define("roles", [], scope="personal", check=_roles, label="我承担的职能",
            help="不属于某一个项目的职责。每项：名称、适用的项目（空表示全部）、识别线索。")

# ---- 项目层 ----
conf.define("status", "active", scope="project", kind="choice", choices=list(STATUS), label="项目状态")
conf.define("engine", "classic", scope="project", kind="choice", choices=list(ENGINES), label="工程类型",
            help="决定任务说明里关于环境和验证的那一段用哪一份。")
conf.define("layout.resource_path", "", scope="project", check=_rel_path, label="资源库在主仓库里的目录",
            help="相对主仓库的路径。留空表示这个项目没有单独的资源库。")
conf.define("resource.writable", False, scope="project", label="允许助手改资源库里的文件",
            help="只在「直接在主仓库里改」的任务里生效，而且只放开改文件，不放开在资源库里提交。")
conf.define("role.accepts", "", scope="project", label="这个项目里哪些事归我")
conf.define("role.declines", "", scope="project", label="这个项目里哪些事不归我")
conf.define("people.reporters", [], scope="project", check=_strs, label="常提需求的人")
conf.define("people.handoff", [], scope="project", check=_strs, label="可以转交的人")
conf.define("noise.patterns", [], scope="project", check=_strs, label="不算真实改动的文件",
            help="路径匹配式。统计改动、判断有没有手动修改时忽略它们。")
conf.define("board.query", "", scope="project", label="巡检用的工单查询条件", help="留空表示这个项目不巡检。")
conf.define("feeds.bundle_ids", [], scope="project", check=_strs, label="这个项目另外的包名")
conf.define("feeds.services", [], scope="project", check=_strs, label="这个项目另外的服务名")
conf.define("jenkins.jobs", {}, scope="project", check=_jobs, label="这个项目的构建任务",
            help='每项：叫法 → {"url": 任务地址, "kind": "daily" / "release" / "submit", "params": {默认参数}}。'
                 "性质没写或不认识的按发布类处理（每次都要确认）。")
conf.define("commands", {}, scope="project", check=_commands, label="这个项目登记的命令",
            help='每项：叫法 → {"argv": [程序, 参数…], "cwd": 相对主仓库的目录, "writes": 是否会改东西}。标准操作只能运行这里登记过的命令。')
conf.define("ops.always_confirm", [], scope="project", check=_strs, label="另外要每次确认的标准操作",
            help="填标准操作的名字。只能追加，内置的永远确认项去不掉。")
conf.define("ops.auto", [], scope="project", check=_strs, label="已经升为自动的标准操作",
            help="填标准操作的名字。这里的操作在这个项目里不再问「开始前确认」，直接执行；"
                 "发布类构建、发消息、改派工单、会改东西的命令仍然每次确认。出一次事故会自动从这里去掉。")


class LazySet:
    """用的时候才读配置的集合：代替原来写在代码里的状态名集合，使用处不用改。"""

    def __init__(self, *keys):
        self._keys = tuple(keys)

    def values(self):
        return frozenset(str(v).strip().lower() for k in self._keys for v in (conf.get(k) or []) if str(v).strip())

    def __contains__(self, item):
        return item in self.values()

    def __iter__(self):
        return iter(self.values())

    def __len__(self):
        return len(self.values())

    def __or__(self, other):
        if isinstance(other, LazySet):
            return LazySet(*self._keys, *other._keys)
        return self.values() | frozenset(other)

    __ror__ = __or__

    def __eq__(self, other):
        return self.values() == (other.values() if isinstance(other, LazySet) else frozenset(other))

    __hash__ = None

    def __repr__(self):
        return f"LazySet({sorted(self.values())})"


def pattern(key):
    """流转名的匹配式。没配置时返回永不匹配的正则。"""
    return conf.get(key) or NEVER


def exclude(key):
    """流转名的排除式。没配置时返回空，表示不排除。"""
    return conf.get(key) or None


def jql_in(field, key):
    """拼「字段 in ("a", "b")」。清单为空是配置错了：拼出一个查不到东西、Jira 会报错的条件，让问题露出来。"""
    names = [str(n).replace('"', "") for n in conf.get(key) or [] if str(n).strip()] or ["（没有配置）"]
    return f'{field} in (' + ", ".join(f'"{n}"' for n in names) + ")"


def _project_names():
    d = store.path("conf", "projects")
    out = []
    try:
        for n in sorted(os.listdir(d)):
            if n.endswith(".json"):
                data = store.load_json(os.path.join(d, n), {})
                name = data.get("name") if isinstance(data, dict) else ""
                if name:
                    out.append(name)
    except OSError:
        pass
    return out


def _merged(team_key, project_key, norm):
    table = {norm(k): v for k, v in (conf.get(team_key) or {}).items()}
    for name in _project_names():
        for extra in conf.get(project_key, project=name) or []:
            table[norm(extra)] = name
    return table


def bundle_map():
    """包名 → 项目：团队那张表，加上各项目自己追加的。"""
    return _merged("feeds.bundle_map", "feeds.bundle_ids", lambda s: str(s).strip().lower())


def service_map():
    """服务名 → 项目。"""
    return _merged("feeds.service_map", "feeds.services", lambda s: re.sub(r"[^a-z0-9]", "", str(s).lower()))


def env_rules(mode, project=None):
    """任务说明里关于环境和验证的那一段。mode：worktree 或 inplace。取不到这个工程类型的就退回原来那一份。"""
    table = conf.get("rules.env." + mode) or {}
    return table.get(conf.get("engine", project=project)) or table.get("classic") or ""


def resource_path(project=None):
    """资源库在主仓库里的目录（用正斜杠，去掉首尾斜杠）。没有返回空串。"""
    p = str(conf.get("layout.resource_path", project=project) or "").replace("\\", "/").strip("/")
    return "" if _rel_path(p) else p


def resource_writable(project=None):
    return bool(resource_path(project)) and conf.get("resource.writable", project=project) is True


def principles(role=""):
    """分工原则，一条一句。本人写了自己的用自己的；没写就按工种取团队里的那一份；工种未知用通用的。"""
    clean = lambda rows: [str(p).strip() for p in rows or [] if str(p).strip()]     # noqa: E731
    mine = clean(conf.get("principles"))
    if mine:
        return mine
    by_role = conf.get("principles.by_role") or {}
    return clean(by_role.get(str(role or ""))) or clean(conf.get("principles.generic"))


JIRA_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

conf.define("jira.check_key_on_save", False, scope="personal", label="保存项目时向 Jira 核对工单键",
            help="打开后，登记或修改工单键时当场问 Jira；查不到的不保存，并说明原因。关着时和以前一样：存下来，查询时跳过无效的键。")


def _jira_get(path, timeout):
    base, token = extend.CTX.jira_base() or "", extend.CTX.jira_token() or ""
    if not base or not token:
        return None
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return 200
    except urllib.error.HTTPError as ex:
        return ex.code
    except Exception:
        return None


def jira_project_exists(key, timeout=8):
    """向 Jira 问这个项目键在不在。True / False；问不了返回 None。
    令牌失效或没登录时，Jira 对看不到的项目同样回「没有」，所以先确认令牌能用，否则「没有」不可信。"""
    if _jira_get("/rest/api/2/myself", timeout) != 200:
        return None
    code = _jira_get(f"/rest/api/2/project/{key}", timeout)
    return True if code == 200 else False if code == 404 else None


def jira_key_problem(key):
    """保存项目的工单键之前问一句。有问题返回给使用者看的原因，没问题、问不了或开关关着返回空串。
    只有令牌确认能用、而 Jira 明确说查不到这个项目时才拦。"""
    key = str(key or "").strip()
    if not key or not conf.get("jira.check_key_on_save"):
        return ""
    if not JIRA_KEY_RE.match(key):
        return f"工单键「{key}」的写法不对：应当是字母开头，只含字母、数字和下划线。没有保存。"
    if jira_project_exists(key) is False:
        return f"Jira 上查不到「{key}」这个项目（键写错了，或者你的账号看不到它）。没有保存。"
    return ""

def notice_chats():
    return [str(x) for x in (conf.get("jira.notice_chats") or []) if str(x).strip()]


def notice_senders():
    return [str(x) for x in (conf.get("jira.notice_senders") or []) if str(x).strip()]
