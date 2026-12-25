"""旁观采集：把使用者没经过助手、自己动手做的事只读地采进统一操作流水（需求文档 3.2）。

四个来源：工单的状态流转、构建的触发、代码提交、Claude 会话。
全部只读：不改工单、不动仓库、不触发构建；会话记录只看元数据，不读也不保存对话正文。
采到的每一条记成一个 observe 事件，由 oplog.fold() 和助手做的事对账：对得上的并进助手的事项，对不上的才算手动。

- collect_*：各来源的采集，纯函数或只读外部，返回一组「旁观记录」；
- run_once：按开关挨个来源采，去重后写事件；状态（水位线、记过的 uid、上次运行时间）存 oplog/observe_state.json；
- tick：后台循环，每分钟看一眼到没到间隔。

查工单、读身份这些现有模块比较重，有的 import 时有副作用：不在顶层 import，用到时在函数里取，
并且都可以由调用方注入替身（run_once 的 deps）。
"""
import json
import os
import posixpath
import re
import threading
import time
from datetime import datetime, timezone

import conf
import extend
import oplog
import platform_compat
import store

SOURCES = ("tickets", "builds", "commits", "sessions")
STATE_FILE = ("oplog", "observe_state.json")
UID_KEEP = 5000             # 每个来源记住最近多少个 uid
OVERLAP_S = 3600            # 每次从水位线往回多看这么久，防止边界上漏
HEAD_BYTES = 64 * 1024      # 一个会话记录文件最多读开头这么多
GIT_TIMEOUT = 30
TITLE_MAX = 60
TICKET_FIELDS = "summary,project"      # 只要标题和所属项目，不取工单正文和评论
TICKET_MAX = 100
GIT_FORMAT = "--format=%H%x1f%ct%x1f%s"     # 完整提交号、提交时间（秒）、说明第一行
_SEP = "\x1f"
_SHA_RE = re.compile(r"[0-9a-fA-F]{40,64}")

_run_lock = threading.Lock()


class NotReady(Exception):
    """这个来源现在采不了（比如还不知道本人的名字）。水位线不前进，下次再试。"""


# ---------- 配置项 ----------

def _at_least(n):
    return lambda v: "" if v >= n else f"不能小于 {n}"


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


def register():
    """登记本模块的配置项。import 时调一次；重复调用只是原样再登记一遍。"""
    conf.define("observe.enabled", False, scope="personal", label="旁观采集",
                help="把没经过助手、自己动手做的事只读地记进操作流水，用来算助手接住了多少；关着时什么都不采。")
    conf.define("observe.tickets", True, scope="personal", label="旁观：工单流转",
                help="采本人在工单系统里改过状态的工单；总开关开了才有用。")
    conf.define("observe.builds", True, scope="personal", label="旁观：构建触发",
                help="采面板已有的构建数据里由本人触发的构建；总开关开了才有用。")
    conf.define("observe.commits", True, scope="personal", label="旁观：代码提交",
                help="采已登记仓库里本人的提交（不含合并提交）；总开关开了才有用。")
    conf.define("observe.sessions", True, scope="personal", label="旁观：Claude 会话",
                help="采在已登记仓库里开的 Claude 会话，只看启动目录、入口类型和时间，不读对话内容；总开关开了才有用。")
    conf.define("observe.every_min", 30, scope="personal", label="旁观采集间隔（分钟）", check=_at_least(5),
                help="每隔多少分钟采一次，最少 5 分钟。")
    conf.define("observe.lookback_days", 7, scope="personal", label="首次采集回看天数", check=_between(1, 60),
                help="第一次采的时候往回看几天，1 到 60 天。")
    conf.define("observe.build_match_min", 30, scope="personal", label="构建对账窗口（分钟）", check=_at_least(0),
                help="助手触发构建后这么多分钟内出现的同名构建算助手的，不算手动。")


register()


def build_match_s():
    """对账时「同名构建算助手的」的时间窗口，秒。统计那边折叠事项时传给 oplog.fold。"""
    return conf.get("observe.build_match_min") * 60


# ---------- 小工具 ----------

def _now():
    return time.time()


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _iso_ts(s):
    """时间文字 → 秒。带时区的按时区算，不带的按本地时间；认不出返回 None。"""
    s = str(s or "").strip()
    if not s:
        return None
    s = re.sub(r"\.\d+", "", s, count=1)                    # 去掉小数秒
    s = re.sub(r"[Zz]$", "+00:00", s)
    s = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", s)           # +0800 → +08:00
    try:
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _any_ts(v):
    """构建数据里的时间：本地时间文字（年-月-日 时:分:秒，可以只到分钟或只有日期），也认秒数和毫秒数。认不出返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        n = float(v)
    else:
        s = str(v).strip()
        if not re.fullmatch(r"\d{10}(\d{3})?(\.\d+)?", s):
            ts = _iso_ts(s)
            return ts if ts is not None else _iso_ts(s.replace("T", " ")[:19])
        n = float(s)
    if n > 1e11:
        n /= 1000.0
    return n if n > 0 else None


def _local_day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _work_item(project, path, ts):
    """零散的手工活按「项目 + 本地日期」归成一件。没有项目名的用仓库目录名顶上。"""
    label = project or os.path.basename(str(path or "").replace("\\", "/").rstrip("/")) or "?"
    return f"work:{label}@{_local_day(ts)}"


def _norm_path(p):
    """路径规范化后再比较：斜杠方向统一、去掉多余的段；Windows 上和带盘符的路径不分大小写。"""
    s = str(p or "").strip().replace("\\", "/")
    if not s:
        return ""
    s = posixpath.normpath(s)
    if os.name == "nt" or re.match(r"^[A-Za-z]:", s):
        s = s.lower()
    return s


def _inside(path, root):
    """path 就是 root，或者在 root 下面（都已规范化）"""
    return path == root or path.startswith(root.rstrip("/") + "/")


# ---------- 工单 ----------

def collect_tickets(search, me_names, since_ts, project_of_key=None, now=None):
    """本人做的工单状态流转。search(jql, fields, expand, n) 返回带变更历史的工单列表。

    查询语句只说「状态被当前用户改过」，不写任何状态名和项目名；状态名只作为数据原样记进 args。
    """
    me = {str(n).strip().lower() for n in me_names or [] if str(n or "").strip()}
    if not me:
        return []
    since_ts = _num(since_ts)
    now = _num(now) or _now()
    days = min(3650, int(max(0.0, now - since_ts) // 86400) + 1)       # 语句只做粗筛，宁可多看一天；下面按秒细筛
    jql = f'status changed BY currentUser() AFTER "-{days}d" ORDER BY updated DESC'
    out = []
    for issue in search(jql, TICKET_FIELDS, "changelog", TICKET_MAX) or []:
        if not isinstance(issue, dict):
            continue
        key = str(issue.get("key") or "").strip()
        if not key:
            continue
        project = ""
        if project_of_key and "-" in key:
            try:
                project = str(project_of_key(key.rsplit("-", 1)[0]) or "")
            except Exception:
                project = ""
        title = str((issue.get("fields") or {}).get("summary") or "")[:TITLE_MAX]
        for h in (issue.get("changelog") or {}).get("histories") or []:
            if not isinstance(h, dict):
                continue
            author = h.get("author") or {}
            who = {str(author.get(k) or "").strip().lower() for k in ("name", "displayName", "key", "emailAddress")}
            if not (who - {""}) & me:
                continue
            ts = _iso_ts(h.get("created"))
            if ts is None or ts < since_ts:
                continue
            changes = [it for it in h.get("items") or [] if isinstance(it, dict) and it.get("field") == "status"]
            if not changes or not str(h.get("id") or ""):
                continue
            out.append({"item": "ticket:" + key, "ts": ts, "project": project, "op": "ticket.transition",
                        "refs": {"ticket": [key]},
                        "args": {"source": "tickets", "from": changes[0].get("fromString") or "",
                                 "to": changes[-1].get("toString") or ""},
                        "uid": f"t:{key}:{h['id']}", "title": title})
    out.sort(key=lambda r: r["ts"])
    return out


# ---------- 构建 ----------

def collect_builds(builds, is_me, since_ts, now=None):
    """面板已有的构建数据里本人触发的。builds 的每一项是一个构建任务最近一次构建，带它的触发人。

    history 里更早的构建没有触发人，不算；但和这一次同一个构建号的历史记录（比如开始时的那条播报）
    可以用来找到这次构建最早出现的时间，对账时更接近触发的时刻。
    """
    since_ts = _num(since_ts)
    now = _num(now) or _now()
    out, seen = [], set()
    for b in builds or []:
        if not isinstance(b, dict):
            continue
        job, number, by = (str(b.get(k) or "").strip() for k in ("job", "number", "by"))
        if not job or not number or not by or not is_me(by):
            continue
        uid = f"b:{job}#{number}"
        if uid in seen:
            continue
        same = [h.get("time") for h in b.get("history") or []
                if isinstance(h, dict) and str(h.get("number") or "").strip() == number]
        times = [t for t in (_any_ts(v) for v in [b.get("time")] + same) if t is not None]
        if times and max(times) < since_ts:
            continue
        args = {"source": "builds", "job": job, "status": str(b.get("status") or "")}
        if b.get("path"):
            args["path"] = str(b["path"])
        if not times:
            args["ts_guess"] = True          # 时间认不出来：先按现在记
        seen.add(uid)
        out.append({"item": f"build:{job}#{number}", "ts": min(times) if times else now,
                    "project": str(b.get("project") or ""), "op": "build.trigger",
                    "refs": {"build": [f"{job}#{number}"]}, "args": args, "uid": uid,
                    "title": f"{job} #{number}"[:TITLE_MAX]})
    out.sort(key=lambda r: r["ts"])
    return out


# ---------- 提交 ----------

def _run_git(args, cwd):
    """默认的 git：起子进程跑只读命令，超时 30 秒；出任何错都返回 (False, "")，不抛异常。
    用公用的子进程封装：输出按 UTF-8 解码、不继承标准输入、Windows 上不弹窗口。"""
    try:
        p = platform_compat.run_utf8([platform_compat.find_executable("git") or "git", *args], cwd=cwd,
                                     timeout=GIT_TIMEOUT, env={"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
        return p.returncode == 0, p.stdout or ""
    except Exception:
        return False, ""


def _ere(s):
    """一段文字在扩展正则里的字面写法"""
    return re.sub(r"([\\.^$*+?()\[\]{}|])", r"\\\1", s)


def _ticket_rx(ticket_keys):
    """认「键-数字」：键按词边界匹配，不分大小写。边界只看英文字母、数字和下划线，紧挨着中文也认。"""
    keys = sorted({str(k).strip().upper() for k in ticket_keys or [] if str(k or "").strip()}, key=len, reverse=True)
    if not keys:
        return None
    return re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(k) for k in keys) + r")-(\d+)(?![A-Za-z0-9_])", re.I)


def _scan_commits(repos, authors, since_ts, ticket_keys, git=None):
    """返回 (旁观记录, 查失败的仓库数, 查过的仓库数)"""
    names = list(dict.fromkeys(str(a).strip() for a in authors or [] if str(a or "").strip()))
    if not names:
        return [], 0, 0          # 不知道是谁就不查，绝不把所有人的提交都算进来
    git = git or _run_git
    since_ts = max(0.0, _num(since_ts))
    rx = _ticket_rx(ticket_keys)
    args = ["log", "--exclude=refs/stash", "--all", "--no-merges", "-i", "--extended-regexp",
            "--author=" + "|".join(_ere(n) for n in names),
            "--since=" + datetime.fromtimestamp(since_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
            GIT_FORMAT]
    out, seen, failed, tried = [], set(), 0, 0
    for r in repos or []:
        if not isinstance(r, dict) or not str(r.get("path") or "").strip():
            continue
        path, project = str(r["path"]).strip(), str(r.get("project") or "").strip()
        tried += 1
        try:
            ok, text = git(args, path)
        except Exception:
            ok, text = False, ""
        if not ok:
            failed += 1
            continue
        for line in str(text or "").split("\n"):
            parts = line.rstrip("\r").split(_SEP, 2)
            if len(parts) != 3 or not _SHA_RE.fullmatch(parts[0]):
                continue
            sha, subject = parts[0].lower(), parts[2].strip()
            try:
                ts = float(parts[1])
            except ValueError:
                continue
            if ts < since_ts or sha in seen:
                continue             # 同一个提交在多个仓库里出现只记一次
            seen.add(sha)
            m = rx.search(subject) if rx else None
            if m:
                key = f"{m.group(1).upper()}-{m.group(2)}"
                item, refs = "ticket:" + key, {"commit": [sha], "ticket": [key]}
            else:
                item, refs = _work_item(project, path, ts), {"commit": [sha]}
            out.append({"item": item, "ts": ts, "project": project, "op": "commit", "refs": refs,
                        "args": {"source": "commits"}, "uid": "c:" + sha, "title": subject[:TITLE_MAX]})
    out.sort(key=lambda r: r["ts"])
    return out, failed, tried


def collect_commits(repos, authors, since_ts, ticket_keys, git=None):
    """已登记仓库里本人的提交（所有分支，不含合并提交和暂存区的存档）。

    repos: [{"project": 项目名, "path": 仓库路径}]；git(args, cwd) -> (ok, 输出) 可以注入。
    说明第一行里出现「已登记的键-数字」的归到那张工单，其余按项目和提交当天归成一件零散手工活。
    某个仓库查不了就跳过，不抛异常。
    """
    return _scan_commits(repos, authors, since_ts, ticket_keys, git)[0]


# ---------- 会话 ----------

def _session_meta(path):
    """会话记录开头的元数据：(启动目录, 入口类型, 开始时间)。每行只取这三个字段，对话正文不取、不留。"""
    cwd, entry, start = "", "", None
    with open(path, "rb") as f:
        head = f.read(HEAD_BYTES)
    for raw in head.split(b"\n"):
        if b'"cwd"' not in raw and b'"entrypoint"' not in raw and b'"timestamp"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue                 # 不是 JSON，或者是被 64KB 截断的半行
        if not isinstance(rec, dict):
            continue
        if not cwd and isinstance(rec.get("cwd"), str):
            cwd = rec["cwd"].strip()
        if not entry and isinstance(rec.get("entrypoint"), str):
            entry = rec["entrypoint"].strip()
        if start is None and isinstance(rec.get("timestamp"), str):
            start = _iso_ts(rec["timestamp"])
        if cwd and entry and start is not None:
            break
    return cwd, entry, start


def collect_sessions(home, repos, since_ts, now=None):
    """在已登记仓库里开的 Claude 会话。home 是 Claude 的配置目录，下面是 projects/<目录编码>/<会话号>.jsonl。

    排除：助手自己起的（入口类型以 sdk 开头）、since_ts 之后没动过的、启动目录不在任何已登记仓库里的。
    目录不存在、文件读不了、某一行不是 JSON，都跳过。
    """
    roots = []
    for r in repos or []:
        p = _norm_path(r.get("path")) if isinstance(r, dict) else ""
        if p:
            roots.append((p, str(r.get("project") or "").strip(), r.get("path")))
    if not home or not roots:
        return []
    roots.sort(key=lambda x: len(x[0]), reverse=True)        # 仓库套仓库时归到最里面的那个
    since_ts = _num(since_ts)
    now = _num(now) or _now()
    base = os.path.join(str(home), "projects")
    try:
        dirs = sorted(os.listdir(base))
    except OSError:
        return []
    out = []
    for d in dirs:
        try:
            names = sorted(n for n in os.listdir(os.path.join(base, d)) if n.endswith(".jsonl"))
        except OSError:
            continue
        for n in names:
            f = os.path.join(base, d, n)
            try:
                mtime = os.path.getmtime(f)
                if mtime < since_ts or not os.path.isfile(f):
                    continue
                cwd, entry, start = _session_meta(f)
            except OSError:
                continue
            if entry.lower().startswith("sdk"):
                continue
            where = _norm_path(cwd)
            hit = next((x for x in roots if where and _inside(where, x[0])), None)
            if not hit:
                continue
            ts = min(mtime, now)
            sid = n[:-len(".jsonl")]
            args = {"source": "sessions"}
            if entry:
                args["entry"] = entry
            if start is not None:
                args["start_ts"] = round(start, 3)
            out.append({"item": _work_item(hit[1], hit[2], ts), "ts": ts, "project": hit[1], "op": "session",
                        "refs": {"session": [sid]}, "args": args, "uid": f"s:{sid}:{_local_day(ts)}"})
    out.sort(key=lambda r: r["ts"])
    return out


# ---------- 没注入时从哪里取 ----------

def _profile():
    import identity
    return identity.load_profile(store.path("profile.json"))


def _projects():
    return [p for p in (extend.CTX.all_projects() or []) if isinstance(p, dict)]


def _default_search():
    import reopen
    return reopen.search


def _default_me_names():
    """本人在工单系统里可能用的名字：身份档案里的各个名字和邮箱，加上后台查到的工单系统显示名"""
    names = []
    try:
        import identity
        prof = _profile()
        names += identity.my_names(prof) + [prof.get("jira_email") or "", prof.get("git_email") or ""]
    except Exception as ex:
        extend.note_error("observe:profile", ex)
    try:
        names += [str(n or "") for n in (extend.CTX.me_jira() or [])]
    except Exception as ex:
        extend.note_error("observe:me_jira", ex)
    return [n for n in dict.fromkeys(str(s).strip() for s in names) if n]


def _default_project_of_key():
    by_key = {}
    for p in _projects():
        k = str(p.get("jira") or "").strip().upper()
        if k:
            by_key.setdefault(k, str(p.get("name") or ""))
    return lambda key: by_key.get(str(key or "").strip().upper(), "")


def _default_builds():
    snap = extend.CTX.snapshot()
    return (snap.get("builds") or []) if isinstance(snap, dict) else []


def _default_is_me():
    import identity
    prof = _profile()
    if not (identity.my_names(prof) or prof.get("git_email") or prof.get("jira_email")):
        raise NotReady("还不知道本人的名字，认不出哪些构建是本人触发的")
    return lambda by: identity.is_me_author(by, prof)


def _default_repos():
    out = []
    for name in extend.CTX.my_projects() or []:
        for r in extend.CTX.repos_of(name) or []:
            path = str((r.get("path") if isinstance(r, dict) else r) or "").strip()
            if path:
                out.append({"project": str(name), "path": path})
    return out


def _default_authors():
    """本人提交代码可能用的名字和邮箱（和「我的周报」按作者查提交用的是同一组）"""
    import identity
    prof = _profile()
    names = identity.my_names(prof)
    for k in ("git_email", "jira_email"):
        em = str(prof.get(k) or "").strip()
        if em and em not in names:
            names.append(em)
    return names


def _default_ticket_keys():
    return sorted({str(p.get("jira") or "").strip().upper() for p in _projects()} - {""})


def _default_home():
    try:
        import workprofile
        return workprofile.claude_home()
    except Exception:
        return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def _dep(deps, name, default):
    return deps[name] if deps.get(name) is not None else default()


# 下面四个函数给 run_once 用，返回 (旁观记录, 这次算不算看过)。
# 「没看」指这次根本没有可看的数据（面板还没有构建数据、还没登记仓库）：水位线不动，等有了数据从原来的位置接着看。
# 后台刚启动时构建数据要过一会儿才有，那时候推进水位线，停机期间的构建就漏了。

def _src_tickets(deps, since, now):
    names = _dep(deps, "me_names", _default_me_names)
    if not names:
        raise NotReady("还不知道本人在工单系统里的名字")
    return collect_tickets(_dep(deps, "search", _default_search), names, since,
                           _dep(deps, "project_of_key", _default_project_of_key), now), True


def _src_builds(deps, since, now):
    builds = _dep(deps, "builds", _default_builds)
    if not builds:
        return [], False
    return collect_builds(builds, _dep(deps, "is_me", _default_is_me), since, now), True


def _src_commits(deps, since, now):
    authors = _dep(deps, "authors", _default_authors)
    if not authors:
        raise NotReady("还不知道本人提交代码用的名字")
    recs, failed, tried = _scan_commits(_dep(deps, "repos", _default_repos), authors, since,
                                        _dep(deps, "ticket_keys", _default_ticket_keys), deps.get("git"))
    if tried and failed == tried:
        raise NotReady("已登记的仓库一个都查不了（git 不可用，或者仓库路径都不对）")
    return recs, tried > 0


def _src_sessions(deps, since, now):
    repos = _dep(deps, "repos", _default_repos)
    if not repos:
        return [], False             # 没有已登记的仓库：不去碰会话目录
    return collect_sessions(_dep(deps, "home", _default_home), repos, since, now), True


_COLLECT = {"tickets": _src_tickets, "builds": _src_builds, "commits": _src_commits, "sessions": _src_sessions}


# ---------- 运行 ----------

def _state_path():
    return store.path(*STATE_FILE)


def _load_state():
    raw = store.load_json(_state_path(), {})
    raw = raw if isinstance(raw, dict) else {}
    srcs = raw.get("sources") if isinstance(raw.get("sources"), dict) else {}
    st = {"v": 1, "last_run": _num(raw.get("last_run")), "sources": {}}
    for name in SOURCES:
        s = srcs.get(name) if isinstance(srcs.get(name), dict) else {}
        uids = s.get("uids") if isinstance(s.get("uids"), list) else []
        st["sources"][name] = {"wm": _num(s.get("wm")), "uids": [str(u) for u in uids][-UID_KEEP:]}
    return st


def _write(records, src):
    """没记过的才写事件。记过的 uid 随写随登记，中途出错也不会丢。返回新记了几条。"""
    seen, n = set(src["uids"]), 0
    try:
        for r in sorted(records, key=lambda r: _num(r.get("ts"))):
            uid = str(r.get("uid") or "")
            if not uid or uid in seen:
                continue
            try:
                oplog.record("observe", r.get("item"), ts=r.get("ts"), who="manual", src="observe",
                             project=r.get("project"), op=r.get("op"), title=r.get("title"), refs=r.get("refs"),
                             args=r.get("args"), uid=uid)
            except (ValueError, TypeError) as ex:
                extend.note_error("observe:record", ex)      # 这一条不合规：跳过，不耽误别的
                continue
            seen.add(uid)
            src["uids"].append(uid)
            n += 1
    finally:
        del src["uids"][:-UID_KEEP]
    return n


def run_once(now=None, deps=None):
    """采一次。总开关关着直接返回；四个来源各看各的开关、各自兜错，互不影响。

    deps 可以注入：search、me_names、builds、is_me、repos、authors、ticket_keys、project_of_key、home、git；
    没注入的从后台绑定的函数和现有模块取。
    返回 {"enabled": True, "tickets": 新记的条数 或 {"error": 原因}, "builds": …, "commits": …, "sessions": …, "at": 时间}。
    """
    if not conf.get("observe.enabled"):
        return {"enabled": False}
    now = _num(now) or _now()
    deps = deps or {}
    out = {"enabled": True}
    with _run_lock:
        st = _load_state()
        try:
            for name in SOURCES:
                if not conf.get("observe." + name):
                    out[name] = 0
                    continue
                src = st["sources"][name]
                # 第一次采往回看若干天；之后从水位线往回多看一会儿
                since = src["wm"] - OVERLAP_S if src["wm"] else now - conf.get("observe.lookback_days") * 86400
                try:
                    records, looked = _COLLECT[name](deps, since, now)
                    out[name] = _write(records, src)
                    if looked:
                        src["wm"] = max(src["wm"], now)
                except Exception as ex:          # 这个来源出错：水位线不动，下次重采这一段
                    out[name] = {"error": (str(ex) if isinstance(ex, NotReady) else repr(ex))[:200]}
                    if not isinstance(ex, NotReady):
                        extend.note_error("observe:" + name, ex)
        finally:
            st["last_run"] = now
            store.save_json(_state_path(), st)
    out["at"] = now
    return out


@extend.loop(60, "observe")
def tick():
    """后台循环每分钟调一次：总开关开着、距上次运行满了间隔才真的采。"""
    if not conf.get("observe.enabled"):
        return None
    now = _now()
    if 0 <= now - _load_state()["last_run"] < conf.get("observe.every_min") * 60:
        return None
    return run_once(now)
