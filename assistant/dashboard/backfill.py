"""补消息：把助手关着、电脑休眠、订阅漏掉的那段时间里的钉钉消息补回实时记录。

默认关。只读钉钉（查 @ 我的消息、列有新消息的会话、读会话历史），不改钉钉里的任何东西。
往实时记录里写的只有监听进程：这里的 Runner 由监听程序的主循环每一圈调一次 tick()，
联网的部分在后台线程里做，读好的结果回到主循环里才写。面板上的按钮只往数据目录放一个请求文件。

- windows()   算出要补的空档，分成近的一段（全补）和更早的一段（只补找我的）；
- to_event()  把一条历史消息换算成实时记录的格式；
- rank()      按四档排先后：单聊、有人 @ 我的群、项目群、其他群；
- fetch() / fetch_far()   读近的一段 / 更早的一段；
- collect()   读一遍并换算、数数，不写；
- Runner      接在监听程序上：记「我还活着」、决定什么时候补、把结果写进实时记录或存成清单；
- keep() / sort_lines()   后台读实时记录的两处用：更早补回来的按补的时刻算三天；有补回来的记录时按消息时间排好。

数据都在数据目录的 backfill/ 下：alive.json（我还活着）、state.json（上一次的结果）、
progress.json（正在读第几个）、request.json（面板提的请求）、preview.json（先看看的清单）。
"""
import json
import os
import queue
import secrets
import threading
import time
from datetime import datetime, timedelta

import conf
import extend
import platform_compat
import store

FMT = "%Y-%m-%d %H:%M:%S"
DIR_NAME = "backfill"
MARGIN_MIN = 10             # 空档往前多留这么多分钟
ALIVE_EVERY_S = 60          # 多久记一次「我还活着」
SLEEP_JUMP_S = 600          # 主循环两圈之间隔了这么久，说明电脑休眠过
ALIVE_FRESH_S = 180         # 「我还活着」在这么久以内，面板就认为监听程序在跑
HOST_OVERLAP_MIN = 30       # 监听程序自己会补收的那段和这里自动补的那段，接头处多重叠这么久，靠消息标识去重
LIST_TIMEOUT_S = 120        # 列会话一次最多等多久
READ_TIMEOUT_S = 60         # 读一个会话最多等多久
OFF_MSG = "补消息没有开启"
NOISE = ("自己发的", "忽略会话", "忽略发送者", "系统提示")
TIER_NAMES = {1: "单聊", 2: "有人 @ 我的群", 3: "我负责的项目的群", 4: "其他群"}
NEAR, FAR = "near", "far"


def _at_least(n):
    return lambda v: "" if v >= n else f"不能小于 {n}"


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


def register():
    conf.define("backfill.enabled", False, scope="personal", label="补消息",
                help="助手关着、电脑休眠那段时间里别人发的消息，启动时自动补回来；关着时不读也不写。")
    conf.define("backfill.max_days", 3, scope="personal", label="最近几天的全补", check=_between(1, 3),
                help="这几天里的消息按范围全补。最多 3，因为后台只研判三天内的消息。")
    conf.define("backfill.far_days", 14, scope="personal", label="更早的最多往回到第几天", check=_between(0, 90),
                help="比上面更早的那段只补 @ 我的和单聊。填得不比上面大就是不补更早的。")
    conf.define("backfill.scope", 4, scope="personal", label="自动补到第几档", check=_between(1, 4),
                help="1 单聊；2 再加上有人 @ 我的群；3 再加上我负责的项目的群；4 全补。"
                     "监听程序自己会补收的那段（刚断开不久的）不归这里管，那一段它全补。")
    conf.define("backfill.min_gap_min", 5, scope="personal", label="空档短于几分钟不补", check=_at_least(1))
    conf.define("backfill.recheck_min", 0, scope="personal", label="开着时每隔几分钟对一次账", check=_at_least(0),
                help="补订阅漏掉的。填 0 表示不对账。")
    conf.define("backfill.max_conversations", 100, scope="personal", label="一次最多读多少个会话", check=_between(1, 500),
                help="按四档排好先后以后才算，所以先被砍掉的是靠后的档；没读到的会列在清单里。")
    conf.define("backfill.max_per_conversation", 300, scope="personal", label="一个会话一次最多读多少条",
                check=_between(1, 5000))
    conf.define("backfill.budget_sec", 300, scope="personal", label="一次最多花多少秒", check=_between(10, 3600))
    conf.define("backfill.preview_keep_min", 30, scope="personal", label="「先看看」的清单保留多少分钟",
                check=_between(1, 1440))


register()


def enabled():
    return bool(conf.get("backfill.enabled"))


def limits():
    return {"max_days": int(conf.get("backfill.max_days")), "far_days": int(conf.get("backfill.far_days")),
            "scope": int(conf.get("backfill.scope")), "min_gap_min": int(conf.get("backfill.min_gap_min")),
            "recheck_min": int(conf.get("backfill.recheck_min")),
            "max_conversations": int(conf.get("backfill.max_conversations")),
            "max_per_conversation": int(conf.get("backfill.max_per_conversation")),
            "budget_sec": int(conf.get("backfill.budget_sec")),
            "preview_keep_min": int(conf.get("backfill.preview_keep_min"))}


def _p(name):
    return store.path(DIR_NAME, name)


def _norm(s):
    """各种写法的时间 -> "年-月-日 时:分:秒"；认不出返回空串。"""
    s = str(s or "").strip().replace("T", " ")[:19]
    try:
        return datetime.strptime(s, FMT).strftime(FMT)
    except ValueError:
        return ""


def _dt(s):
    s = _norm(s)
    return datetime.strptime(s, FMT) if s else None


def _str(d):
    return d.strftime(FMT) if d else ""


# ---------- 后台读实时记录的两处用 ----------
def keep(e, since):
    """这条记录现在还在不在「最近几天」的范围里。since 是 "年-月-日"。
    普通记录看消息本来的时间；更早补回来的看补的时刻，也就是补回来以后留同样多天。"""
    when = str(e.get("create_time") or e.get("t") or "")[:10]
    if when >= since:
        return True
    return e.get("backfill") == FAR and str(e.get("t") or "")[:10] >= since


def sort_lines(lines):
    """实时记录的若干行。里面没有补回来的记录时原样返回；有的话按消息时间排好（同一时间保持原来的先后），
    同一条消息只留第一次出现的。补回来的记录在文件里的位置比它实际的时间靠后，不排的话前文会接错。"""
    if not any('"backfill"' in ln for ln in lines):
        return lines
    rows, seen, last = [], set(), ""
    for i, ln in enumerate(lines):
        try:
            e = json.loads(ln)
        except ValueError:
            rows.append((last, i, ln))
            continue
        if not isinstance(e, dict):
            rows.append((last, i, ln))
            continue
        mid = e.get("message_id")
        if mid and mid in seen:
            continue
        seen.add(mid)
        last = str(e.get("create_time") or e.get("t") or "")[:19] or last
        rows.append((last, i, ln))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows]


# ---------- 算空档 ----------
def windows(now, last_alive, last_event, max_days, far_days, margin_min=MARGIN_MIN, min_gap_min=5):
    """返回 {"near": (起, 止) 或 None, "far": (起, 止) 或 None, "older_skipped": 更早的有没有没补的, "why": 不补的原因}。
    last_alive 是上次确认监听程序活着的时刻，没有时用 last_event（实时记录里最后一条的时间）。"""
    out = {"near": None, "far": None, "older_skipped": False, "why": ""}
    base = last_alive or last_event
    if not base:
        out["why"] = "不知道上次是什么时候停的"
        return out
    if base > now:
        out["why"] = "上次的时间比现在还晚"
        return out
    if now - base < timedelta(minutes=min_gap_min):
        out["why"] = "空档太短"
        return out
    start = base - timedelta(minutes=margin_min)
    near_floor = now - timedelta(days=max_days)
    out["near"] = (max(start, near_floor), now)
    if start < near_floor:
        far_floor = now - timedelta(days=far_days)
        if far_days > max_days:
            out["far"] = (max(start, far_floor), near_floor)
            out["older_skipped"] = start < far_floor
        else:
            out["older_skipped"] = True
    return out


def manual_windows(now, days, far, max_days, far_days):
    """面板上手动选的范围：往回 days 天；far 为真而且选满了 max_days 时，再加上更早的一段。"""
    days = max(1, min(int(days or max_days), max_days))
    out = {"near": (now - timedelta(days=days), now), "far": None, "older_skipped": False, "why": ""}
    if far and days == max_days and far_days > max_days:
        out["far"] = (now - timedelta(days=far_days), now - timedelta(days=max_days))
    return out


# ---------- 换算 ----------
def to_event(msg, conv, my_names, my_id, now, mark, classify, cfg, at_me=False):
    """一条历史消息 -> 实时记录的一行。msg 是读历史或查「@ 我的消息」得到的一条；conv 是 {id, name, type}。
    写法照监听程序收实时消息的那一段，规则初筛调用的也是它的函数。没有标识或时间的返回 None。"""
    mid = str(msg.get("messageId") or "").strip()
    when = _norm(msg.get("createTime") or msg.get("time"))
    if not mid or not when:
        return None
    direct = conv.get("type") != "group"
    kind = "all-direct" if direct else "all-group"
    sender = str(msg.get("sender") or "")
    text = str(msg.get("text") or "").strip()
    q = msg.get("quotedMessage") if isinstance(msg.get("quotedMessage"), dict) else {}
    if q:
        text += f"\n[引用] {q.get('sender') or ''}: {q.get('text') or ''}"
    cid = str(msg.get("conversationId") or conv.get("id") or "")
    name = str(conv.get("name") or "")
    chat = (name or sender or "单聊") if direct else (name or cid)
    named = any(f"@{n}" in text for n in my_names)
    ids = msg.get("atOpenDingTalkIds") if isinstance(msg.get("atOpenDingTalkIds"), list) else []
    mentioned = bool(at_me or (my_id and my_id in ids) or (not my_id and named))
    if mentioned and my_names and not named:
        text = f"@{my_names[0]} " + text
    ok, reason = classify(chat, "" if direct else sender, text, 1, cfg, my_names)
    if direct and sender and any(s in sender for s in cfg.get("ignore_senders") or []):
        ok, reason = False, "忽略发送者"
    if direct and sender and sender in my_names:
        ok, reason = False, "自己发的"
    return {"t": _str(now), "create_time": when, "message_id": mid, "conversation_id": cid, "kind": kind,
            "chat": chat, "sender": sender, "sender_odid": str(msg.get("senderId") or ""),
            "quoted_sender": str(q.get("sender") or ""), "content": text, "mentioned": mentioned,
            "is_req": bool(ok), "reason": reason, "backfill": mark}


# ---------- 排先后 ----------
def tier_of(conv, at_conv_ids, project_words):
    if conv.get("type") != "group":
        return 1
    if conv.get("id") in at_conv_ids:
        return 2
    name = str(conv.get("name") or "").lower()
    if any(w and w.lower() in name for w in project_words):
        return 3
    return 4


def rank(convs, at_conv_ids, project_words, scope=4):
    """按四档排好。返回 (范围以内的, 范围以外的)；同一档里最近有消息的在前。每个会话带上 tier。"""
    rows = [dict(c, tier=tier_of(c, at_conv_ids, project_words)) for c in convs]
    rows.sort(key=lambda c: str(c.get("latest") or ""), reverse=True)
    rows.sort(key=lambda c: c["tier"])
    return [c for c in rows if c["tier"] <= scope], [c for c in rows if c["tier"] > scope]


def project_words():
    """我配置的项目名和别名（两个字以上的）。认「项目群」用，和现有按群名认项目是同一个办法。"""
    data = store.load_json(store.path("projects.json"), {})
    out = []
    for p in (data.get("projects") if isinstance(data, dict) else None) or []:
        if not isinstance(p, dict):
            continue
        for w in [p.get("name")] + list(p.get("aliases") or []):
            w = str(w or "").strip()
            if len(w) >= 2 and w not in out:
                out.append(w)
    return out


# ---------- 读钉钉 ----------
def default_dws(args, timeout=60):
    """跑一条只读的钉钉命令，返回 (解析好的 JSON, 错误说明)。"""
    try:
        os.makedirs(_p(""), exist_ok=True)
        p = platform_compat.run_dws(list(args) + ["-f", "json"], timeout=timeout, cwd=_p(""))
    except Exception as ex:
        return None, f"钉钉命令行跑不起来：{ex!r}"[:200]
    try:
        obj = json.loads(p.stdout or "")
    except ValueError:
        return None, ("钉钉命令行返回的不是 JSON：" + (p.stderr or p.stdout or "")[:160]).strip()
    if not isinstance(obj, dict):
        return None, "钉钉命令行返回的内容不对"
    if p.returncode != 0 or obj.get("error"):
        e = obj.get("error")
        said = str(e.get("message") or "") if isinstance(e, dict) else ""
        return None, ("钉钉命令行报错：" + (said or json.dumps(e or p.stderr or "", ensure_ascii=False))[:200])
    return obj, ""


_NO_FLAG = set()    # 这台机器上的钉钉命令行不认的参数。各版本不一样：有的版本列会话不认 --page-all（它自己就翻页）


def _try_flag(dws, args, flag, timeout):
    """带着 flag 跑；命令行说不认识这个参数，就去掉它再跑一次，并记住以后不带。"""
    if flag not in _NO_FLAG:
        obj, err = dws(args + [flag], timeout=timeout)
        if obj is not None or not ("unknown flag" in err and flag in err):
            return obj, err
        _NO_FLAG.add(flag)
    return dws(args, timeout=timeout)


def _at_me(dws, start, now=None):
    """start 以后 @ 我的消息。按天数要（有的版本没有按起点要的参数），多要两天，再按起点筛。"""
    days = max(1, min(3650, ((now or datetime.now()).date() - start.date()).days + 2))
    obj, err = dws(["chat", "+at-me", "--days", str(days), "--page-all", "--page-limit", "50", "--no-reactions"],
                   timeout=READ_TIMEOUT_S)
    if obj is None:
        return [], err, False
    since = _str(start)
    msgs = [m for m in (obj.get("messages") or [])
            if isinstance(m, dict) and _norm(m.get("time") or m.get("createTime")) >= since]
    return msgs, "", obj.get("complete") is not False


def _list_convs(dws, start, end, timeout):
    t = max(5, int(timeout))
    obj, err = _try_flag(dws, ["chat", "+recent-conversations", "--start", _str(start), "--end", _str(end),
                               "--page-limit", "500", "--timeout", str(t), "--total-timeout", str(t)],
                         "--page-all", t + 30)
    if obj is None:
        return [], err, False
    data = obj.get("data") if isinstance(obj.get("data"), dict) else obj
    out = []
    for c in data.get("conversations") or []:
        if isinstance(c, dict) and c.get("conversationId"):
            out.append({"id": str(c["conversationId"]), "name": str(c.get("name") or ""),
                        "type": "group" if c.get("type") == "group" else "direct",
                        "latest": str(c.get("latestMessageTime") or "")})
    return out, "", data.get("complete") is not False


def _read_conv(dws, cid, start, end, cap):
    obj, err = dws(["chat", "+chat-messages", "--conversation-id", cid, "--start", _str(start), "--end", _str(end),
                    "--order", "asc", "--page-all", "--page-limit", "100", "--max-items", str(cap), "--no-reactions"],
                   timeout=READ_TIMEOUT_S)
    if obj is None:
        return None, err, False
    msgs = [m for m in (obj.get("messages") or []) if isinstance(m, dict)]
    return msgs, "", obj.get("complete") is not False and len(msgs) < cap


def _rename(convs, names):
    """群名优先用实时记录里已经在用的那个，同一个会话前后的写法才一致。单聊不换：实时记录里记的可能是发送人。"""
    for c in convs:
        known = (names or {}).get(c["id"])
        if c["type"] == "group" and known and known != c["id"]:
            c["name"] = known
    return convs


def _ignored(name, cfg):
    return any(k and k in name for k in cfg.get("ignore_chats") or [])


def _inside(m, start, end):
    w = _dt(m.get("createTime") or m.get("time"))
    return bool(w and start <= w < end)


def plan(start, end, dws, cfg, words, deadline, scope=4, only=None, names=None):
    """近的一段先读哪些：查 @ 我的、列会话、去掉忽略的、按四档排好。
    返回 {"todo": 要读的（带 tier、at）, "beyond": 范围以外的, "notes", "error"}。only 给了就只留这些会话，不管档位。"""
    out = {"todo": [], "beyond": [], "notes": [], "error": ""}
    at_msgs, err, _ = _at_me(dws, start)
    if err:
        out["notes"].append("没查到 @ 我的消息，第 2 档当作没有：" + err)
    at_ids = {str(m.get("conversationId")) for m in at_msgs if _inside(m, start, end)}
    convs, err, complete = _list_convs(dws, start, end, min(LIST_TIMEOUT_S, max(5, deadline - time.time())))
    if err:
        out["error"] = err
        return out
    if not complete:
        out["notes"].append("这段时间的会话没有列全")
    convs = [c for c in _rename(convs, names) if not _ignored(c["name"], cfg)]
    todo, beyond = rank(convs, at_ids, words, 4 if only is not None else scope)
    if only is not None:
        todo = [c for c in todo if c["id"] in only]
    out["todo"] = [dict(c, at=c["id"] in at_ids) for c in todo]
    out["beyond"] = [dict(c, at=c["id"] in at_ids, why="不在自动补的范围里") for c in beyond]
    return out


def read(convs, start, end, dws, lim, deadline, progress=None, used=0):
    """按给的先后逐个读。返回 {"convs": 读到的（带 msgs、complete）, "unread": 没读到的（带 why）}。
    used 是这一次已经读过多少个会话，几段合起来算上限。"""
    out = {"convs": [], "unread": []}
    for i, c in enumerate(convs):
        if used + len(out["convs"]) >= lim["max_conversations"]:
            out["unread"].append(dict(c, why="到了一次最多读的会话数"))
            continue
        if time.time() >= deadline:
            out["unread"].append(dict(c, why="到了一次最多花的时间"))
            continue
        if progress:
            progress(i, len(convs))
        msgs, err, complete = _read_conv(dws, c["id"], start, end, lim["max_per_conversation"])
        if msgs is None:
            out["unread"].append(dict(c, why="没读成：" + err))
            continue
        out["convs"].append(dict(c, msgs=msgs, complete=complete))
    return out


def fetch(start, end, dws, lim, cfg, words, deadline, scope=4, only=None, progress=None, used=0):
    """读近的一段：plan() 加 read()。返回 {"convs", "unread", "notes", "error"}。"""
    p = plan(start, end, dws, cfg, words, deadline, scope=scope, only=only)
    out = {"convs": [], "unread": list(p["beyond"]), "notes": p["notes"], "error": p["error"]}
    if p["error"]:
        return out
    got = read(p["todo"], start, end, dws, lim, deadline, progress=progress, used=used)
    out["convs"], out["unread"] = got["convs"], out["unread"] + got["unread"]
    return out


def fetch_far(start, end, dws, lim, cfg, deadline, known_kinds=None, only=None, progress=None, used=0, names=None):
    """读更早的一段：只要 @ 我的消息和单聊。返回的形状和 fetch() 一样，会话都带 far=True；@ 我的那些消息带 _at。"""
    out = {"convs": [], "unread": [], "notes": [], "error": ""}
    known_kinds = known_kinds or {}
    at_msgs, err, complete = _at_me(dws, start)
    if err:
        out["notes"].append("三天以前 @ 我的消息没查到：" + err)
    elif not complete:
        out["notes"].append("三天以前 @ 我的消息没有拉全")
    listed, err, complete = _list_convs(dws, start, end, min(LIST_TIMEOUT_S, max(5, deadline - time.time())))
    if err:
        out["notes"].append("三天以前的单聊没列出来：" + err)
    elif not complete:
        out["notes"].append("三天以前的会话没有列全，单聊可能有漏")
    types = {c["id"]: c for c in _rename(listed, names)}
    by_conv = {}
    for m in at_msgs:
        if _inside(m, start, end):
            by_conv.setdefault(str(m.get("conversationId") or ""), []).append(dict(m, _at=True))
    rows = {}
    for cid, msgs in by_conv.items():
        hit = types.get(cid)
        typ = hit["type"] if hit else ("direct" if known_kinds.get(cid) == "all-direct" else "group")
        name = hit["name"] if hit and hit["name"] else str(msgs[0].get("conversation") or "")
        if typ == "group" and (names or {}).get(cid) and names[cid] != cid:
            name = names[cid]
        rows[cid] = {"id": cid, "name": name, "type": typ, "tier": 1 if typ != "group" else 2, "far": True, "at": True,
                     "latest": max(str(m.get("time") or "") for m in msgs), "msgs": msgs, "complete": True}
    directs = [c for c in listed if c["type"] != "group"]
    directs.sort(key=lambda c: c["latest"], reverse=True)
    for cid, row in list(rows.items()):
        if _ignored(row["name"], cfg) or (only is not None and cid not in only):
            rows.pop(cid)
    out["convs"] += [r for r in rows.values() if r["type"] == "group"]
    for i, c in enumerate(directs):
        if _ignored(c["name"], cfg) or (only is not None and c["id"] not in only):
            continue
        row = dict(c, tier=1, far=True, at=c["id"] in rows)
        if used + len(out["convs"]) >= lim["max_conversations"]:
            out["unread"].append(dict(row, why="到了一次最多读的会话数"))
            continue
        if time.time() >= deadline:
            out["unread"].append(dict(row, why="到了一次最多花的时间"))
            continue
        if progress:
            progress(i, len(directs))
        msgs, err, complete = _read_conv(dws, c["id"], start, end, lim["max_per_conversation"])
        if msgs is None:
            out["unread"].append(dict(row, why="没读成：" + err))
            continue
        got = {str(m.get("messageId")) for m in msgs}
        extra = [m for m in (rows.get(c["id"]) or {}).get("msgs", []) if str(m.get("messageId")) not in got]
        out["convs"].append(dict(row, msgs=msgs + extra, complete=complete))
    listed_direct = {c["id"] for c in directs}
    out["convs"] += [r for r in rows.values() if r["type"] != "group" and r["id"] not in listed_direct]
    return out


# ---------- 读一遍、换算、数数（不写） ----------
def live_index(events_file, days, now=None):
    """实时记录里最近 days 天的消息：{"ids": 标识的集合, "kinds": {会话: 种类}, "names": {会话: 会话名},
    "my_id": 我自己的标识, "last": 最后一条的时间}。"""
    out = {"ids": set(), "kinds": {}, "names": {}, "my_id": "", "last": ""}
    since = ((now or datetime.now()) - timedelta(days=days)).strftime("%Y-%m-%d")
    mine = {}
    try:
        with open(events_file, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                out["last"] = str(e.get("t") or out["last"])
                if e.get("conversation_id") and e.get("kind") in ("all-group", "all-direct"):
                    out["kinds"][e["conversation_id"]] = e["kind"]
                    if e.get("chat") and not e.get("backfill"):
                        out["names"][e["conversation_id"]] = str(e["chat"])
                if e.get("reason") == "自己发的" and e.get("sender_odid"):
                    mine[e["sender_odid"]] = mine.get(e["sender_odid"], 0) + 1
                if str(e.get("create_time") or e.get("t") or "")[:10] >= since and e.get("message_id"):
                    out["ids"].add(str(e["message_id"]))
    except OSError:
        pass
    if mine:
        out["my_id"] = max(mine, key=mine.get)
    return out


def _row(c, recs, live_ids, read=True):
    fresh = [r for r in recs if r["message_id"] not in live_ids]
    return {"id": c["id"], "name": c.get("name") or "", "type": c.get("type") or "group", "tier": c.get("tier") or 4,
            "far": bool(c.get("far")), "at": bool(c.get("at")), "read": read, "complete": c.get("complete", True),
            "total": len(recs), "new": len(fresh), "req": sum(1 for r in fresh if r["is_req"]),
            "why": c.get("why") or ""}


def collect(win, deps, only_near=None, only_far=None, scope=None, progress=None):
    """照 win 的两段各读一遍，换算好，数好。不写任何东西。
    deps：dws、cfg、my_names、classify、events_file、now（可选，返回现在的时刻）。
    返回 {"rows": 每个会话一行, "records": {会话: [实时记录的行]}, "notes", "error", "start", "end", "far", "older_skipped"}。"""
    lim = limits()
    now = (deps.get("now") or datetime.now)()
    dws, cfg = deps.get("dws") or default_dws, deps["cfg"]
    near, far = win.get("near"), win.get("far")
    span = max(lim["max_days"], lim["far_days"] if far else 0) + 1
    live = live_index(deps["events_file"], span, now)
    deadline = time.time() + lim["budget_sec"]
    words = project_words()
    scope = lim["scope"] if scope is None else scope
    res = {"rows": [], "records": {}, "notes": [], "error": "", "start": _str(near[0]) if near else "",
           "end": _str(near[1]) if near else "", "far": [_str(far[0]), _str(far[1])] if far else None,
           "older_skipped": bool(win.get("older_skipped"))}
    parts = []

    def step(name):
        return (lambda i, n: progress(name, i, n)) if progress else None

    if near and only_near != set():
        p = plan(near[0], near[1], dws, cfg, words, deadline, scope=scope, only=only_near, names=live["names"])
        if p["error"]:
            res["error"] = p["error"]
            return res
        first = [c for c in p["todo"] if c["tier"] <= 2] if far else p["todo"]
        later = [c for c in p["todo"] if c["tier"] > 2] if far else []
        a = read(first, near[0], near[1], dws, lim, deadline, progress=step("读最近的"))
        parts.append(({"convs": a["convs"], "unread": a["unread"] + p["beyond"], "notes": p["notes"]}, NEAR))
    else:
        later = []
    if far and only_far != set():
        used = sum(len(x["convs"]) for x, _ in parts)
        b = fetch_far(far[0], far[1], dws, lim, cfg, deadline, known_kinds=live["kinds"], only=only_far,
                      progress=step("读三天以前找我的"), used=used, names=live["names"])
        parts.append((b, FAR))
    if later:                                   # 项目群和其他群排在「三天以前找我的」后面
        used = sum(len(x["convs"]) for x, _ in parts)
        c2 = read(later, near[0], near[1], dws, lim, deadline, progress=step("读最近的"), used=used)
        parts.append(({"convs": c2["convs"], "unread": c2["unread"], "notes": []}, NEAR))
    for part, mark in parts:
        res["notes"] += part["notes"]
        for c in part["convs"]:
            recs = []
            for m in c["msgs"]:
                r = to_event(m, c, deps["my_names"], live["my_id"], now, mark, deps["classify"], cfg, at_me=bool(m.get("_at")))
                if r:
                    recs.append(r)
            recs.sort(key=lambda r: r["create_time"])
            key = ("far:" if mark == FAR else "") + c["id"]
            res["rows"].append(dict(_row(dict(c, far=mark == FAR), recs, live["ids"]), key=key))
            res["records"][key] = [r for r in recs if r["message_id"] not in live["ids"]]
        for c in part["unread"]:
            key = ("far:" if mark == FAR else "") + c["id"]
            res["rows"].append(dict(_row(dict(c, far=mark == FAR), [], set(), read=False), key=key))
    return res


def totals(rows, records):
    fresh = [r for recs in records.values() for r in recs]
    return {"conversations": sum(1 for r in rows if r["read"]), "new": len(fresh),
            "req": sum(1 for r in fresh if r["is_req"]),
            "worth": sum(1 for r in fresh if r["reason"] not in NOISE),
            "unread": sum(1 for r in rows if not r["read"]),
            "incomplete": sum(1 for r in rows if r["read"] and not r["complete"])}


def summary_text(tot):
    """一次补完以后的汇总提醒；不用提醒时返回空串。"""
    if not tot.get("worth"):
        return ""
    s = f"补回 {tot['worth']} 条关闭期间的消息"
    if tot.get("req"):
        s += f"，其中 {tot['req']} 条可能是需求"
    if tot.get("unread"):
        s += f"。还有 {tot['unread']} 个会话没有补，可以在档案页里选"
    return s


# ---------- 接在监听程序上 ----------
class Runner:
    """mon 是监听程序这个模块（用它的 classify、log、EVENTS_FILE、MSG_LOG、REQ_MD）。
    tick() 每一圈调一次，返回这一圈写进实时记录的消息标识，监听程序把它们记进「见过的」。"""

    def __init__(self, mon, cfg, my_names, deps=None):
        self.mon, self.cfg, self.my_names = mon, cfg, list(my_names or [])
        self.deps = dict(deps or {})
        self.clock = self.deps.get("clock") or time.time
        self.now = self.deps.get("now") or datetime.now
        self.ready = queue.Queue()
        self.job = None
        self.auto_done = False          # 启动后的那一次自动补做过没有（开关是后来才打开的，就等到打开时做）
        self.owed = None                # 休眠回来以后欠着没补的起点
        self.prev_tick = self.clock()
        self.alive_at = 0.0
        self.started = self.now()
        self.last_stop = _dt((store.load_json(_p("alive.json"), {}) or {}).get("t"))
        if not self.last_stop:          # 头一回用，没有心跳：拿这时实时记录里最后一条的时间顶替
            try:
                self.last_stop = _dt(live_index(self.mon.EVENTS_FILE, 400, self.started)["last"])
            except Exception:
                self.last_stop = None
        self.check_end = None
        self._drop("progress.json")     # 上一次没做完留下的

    # -- 小工具 --
    def _log(self, msg):
        try:
            self.mon.log("[补消息] " + msg)
        except Exception:
            pass

    def _deps(self):
        return {"dws": self.deps.get("dws") or default_dws, "cfg": self.cfg, "my_names": self.my_names,
                "classify": self.mon.classify, "events_file": self.mon.EVENTS_FILE, "now": self.now}

    def _host_fill(self):
        """监听程序自己会补收多久以内的空档（秒）。它没有这个本事就是 0。"""
        try:
            sec = int(getattr(self.mon, "FILL_MAX_SEC", 0) or 0)
        except (TypeError, ValueError):
            sec = 0
        return sec if sec > 0 and callable(getattr(self.mon, "fetch_history", None)) else 0

    def _beat(self, force=False):
        t = self.clock()
        if force or t - self.alive_at >= ALIVE_EVERY_S:
            self.alive_at = t
            try:
                store.save_json(_p("alive.json"), {"t": _str(self.now()), "host_fill_sec": self._host_fill()})
            except OSError:
                pass

    def _progress(self, phase, i, n):
        try:
            store.save_json(_p("progress.json"), {"phase": phase, "done": i, "total": n, "t": _str(self.now())})
        except OSError:
            pass

    def _spawn(self, job):
        """job：{"mode", "dry", "win", "only_near", "only_far", "scope", "carry"}。联网的部分在后台线程里做。"""
        self.job = job
        self._progress("准备", 0, 0)

        def work():
            try:
                res = collect(job["win"], self._deps(), only_near=job.get("only_near"), only_far=job.get("only_far"),
                              scope=job.get("scope"), progress=self._progress)
            except Exception as ex:
                res = {"rows": [], "records": {}, "notes": [], "error": f"补消息出错：{ex!r}"[:300], "start": "",
                       "end": "", "far": None, "older_skipped": False}
            self.ready.put((job, res))

        if self.deps.get("sync"):
            work()
        else:
            threading.Thread(target=work, daemon=True, name="backfill").start()

    # -- 写 --
    def _write(self, recs, seen_set, pending):
        """把换算好的行写进实时记录。写之前再去一次重：实时那边已经见过的、正等着写的、文件里已有的都跳过。"""
        if not recs:
            return []
        have = live_index(self.mon.EVENTS_FILE, 400, self.now())["ids"]
        done = []
        recs = sorted(recs, key=lambda r: r["create_time"])
        os.makedirs(os.path.dirname(self.mon.EVENTS_FILE), exist_ok=True)
        with open(self.mon.EVENTS_FILE, "a", encoding="utf-8") as ev, open(self.mon.MSG_LOG, "a", encoding="utf-8") as lg:
            for r in recs:
                mid = r["message_id"]
                if mid in have or mid in seen_set or mid in pending:
                    continue
                have.add(mid)
                r = dict(r, t=_str(self.now()))
                ev.write(json.dumps(r, ensure_ascii=False) + "\n")
                flat = r["content"].replace("\n", " ⏎ ")
                lg.write(f"{self.now():%F %T}\t{'需求' if r['is_req'] else '-'}\t{r['chat']}\t{r['sender']}\t{flat}"
                         f"\t补回来的 · {r['reason']}\n")
                if r["is_req"]:
                    self._req_line(r, flat)
                done.append(r)
        return done

    def _req_line(self, r, flat):
        who = "单聊" if r["kind"] == "all-direct" else (r["sender"] or "")
        try:
            with open(self.mon.REQ_MD, "a", encoding="utf-8") as f:
                f.write(f"- **{r['create_time'][:16]}** [{r['chat']}] {who}：{flat} （补回来的 · {r['reason']}）\n")
        except OSError:
            pass

    # -- 一次读完以后 --
    def _finish(self, job, res, seen_set, pending):
        rows, records = res["rows"], res["records"]
        base = {"t": _str(self.now()), "mode": job["mode"], "dry": bool(job.get("dry")), "start": res["start"],
                "end": res["end"], "far": res["far"], "older_skipped": res["older_skipped"], "notes": res["notes"][:10],
                "error": res["error"]}
        if res["error"]:
            self._log("没有补成：" + res["error"])
            self._save_state("looked" if job.get("dry") else "last", dict(base, totals=totals([], {})))
            return []
        if job.get("dry"):
            pid = self.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
            store.save_json(_p("preview.json"), {"id": pid, "t": base["t"], "cached": True, "start": res["start"],
                                                 "end": res["end"], "far": res["far"], "rows": rows, "records": records})
            self._save_state("looked", dict(base, totals=totals(rows, records), preview=pid))
            self._log(f"先看看：{len(rows)} 个会话，实时记录里没有的 {totals(rows, records)['new']} 条")
            return []
        carry = job.get("carry") or []            # 「补选中的」里从清单直接取出来的那些
        todo = carry + [r for recs in records.values() for r in recs]
        written = self._write(todo, seen_set, pending)
        tot = totals(rows, records)
        tot.update(new=len(written), req=sum(1 for r in written if r["is_req"]),
                   worth=sum(1 for r in written if r["reason"] not in NOISE))
        tot["conversations"] += int(job.get("carry_convs") or 0)
        unread = [r for r in rows if not r["read"]]
        left = job.get("left") or []              # 「先看看」读过、这次没勾的：连同读到的内容留着，过期时间不变
        keep_rows = left + (job.get("rest") or []) + unread
        if job["mode"] == "recheck":
            pass                                  # 定时对账不动清单，免得把正在看的冲掉
        elif keep_rows:
            store.save_json(_p("preview.json"), {"id": self.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2),
                                                 "t": job.get("made") if left else base["t"], "cached": bool(left),
                                                 "start": res["start"] or job.get("start", ""),
                                                 "end": res["end"] or job.get("end", ""), "far": res["far"] or job.get("far"),
                                                 "rows": keep_rows, "records": job.get("left_records") if left else {}})
        else:
            self._drop("preview.json")
        self._save_state("last", dict(base, totals=tot))
        self._log(f"读了 {tot['conversations']} 个会话，补回 {tot['new']} 条，其中 {tot['req']} 条可能是需求，"
                  f"{tot['unread']} 个会话没读到")
        if job["mode"] != "recheck" or tot["req"]:
            text = summary_text(tot)
            if text:
                try:
                    (self.deps.get("notify") or platform_compat.emit_notification)("钉钉消息已补回", text, category="req")
                except Exception:
                    pass
        return [r["message_id"] for r in written]

    def _save_state(self, key, value):
        """last 是上一次真的补的结果，looked 是上一次「先看看」的结果，notice 是没做成的请求和原因。"""
        st = store.load_json(_p("state.json"), {})
        st = st if isinstance(st, dict) else {}
        st[key] = value
        if key != "notice":
            st.pop("notice", None)
        store.save_json(_p("state.json"), st)

    def _refuse(self, msg):
        self._log(msg)
        self._save_state("notice", {"t": _str(self.now()), "msg": msg})

    def _drop(self, name):
        try:
            os.remove(_p(name))
        except OSError:
            pass

    # -- 面板提的请求 --
    def _take_request(self, seen_set, pending):
        req = store.load_json(_p("request.json"), None)
        if not isinstance(req, dict):
            return []
        self._drop("request.json")
        lim, now = limits(), self.now()
        kind = req.get("kind")
        if kind in ("preview", "run"):
            if req.get("since") == "stop" and self.last_stop:
                win = windows(now, self.last_stop, None, lim["max_days"], lim["far_days"], min_gap_min=0)
            else:
                win = manual_windows(now, req.get("days"), bool(req.get("far")), lim["max_days"], lim["far_days"])
            if not win["near"]:
                self._refuse(win["why"] or "没有要补的")
                return []
            self._spawn({"mode": "manual", "dry": kind == "preview", "win": win,
                         "scope": 4 if kind == "preview" else None})
            return []
        if kind == "apply":
            return self._apply(req, seen_set, pending)
        return []

    def _apply(self, req, seen_set, pending):
        """补选中的：读过的直接从清单里取，没读过的现在去读。"""
        lim, now = limits(), self.now()
        pv = store.load_json(_p("preview.json"), None)
        err = ""
        if not isinstance(pv, dict) or pv.get("id") != req.get("id"):
            err = "清单已经换过了，请重新看一遍"
        elif pv.get("cached") and (not _dt(pv.get("t")) or now - _dt(pv["t"]) > timedelta(minutes=lim["preview_keep_min"])):
            err = "清单过期了，请重新看一遍"
            self._drop("preview.json")
        if err:
            self._refuse(err)
            return []
        picked = {str(k) for k in req.get("convs") or []}
        rows = [r for r in pv.get("rows") or [] if isinstance(r, dict)]
        carry = [rec for r in rows if r.get("read") and r.get("key") in picked
                 for rec in (pv.get("records") or {}).get(r["key"], [])]
        carry_convs = sum(1 for r in rows if r.get("read") and r.get("key") in picked)
        unread = [r for r in rows if not r.get("read") and r.get("key") in picked]
        rest = [r for r in rows if not r.get("read") and r.get("key") not in picked]
        left = [r for r in rows if r.get("read") and r.get("key") not in picked]      # 读过、这次没勾的：留在清单里
        left_keys = {r.get("key") for r in left}
        job = {"mode": "manual", "dry": False, "carry": carry, "carry_convs": carry_convs, "rest": rest,
               "left": left if pv.get("cached") else [], "made": pv.get("t", ""),
               "left_records": {k: v for k, v in (pv.get("records") or {}).items() if k in left_keys},
               "start": pv.get("start", ""), "end": pv.get("end", ""), "far": pv.get("far")}
        if not unread:
            res = {"rows": [], "records": {}, "notes": [], "error": "", "start": pv.get("start", ""),
                   "end": pv.get("end", ""), "far": pv.get("far"), "older_skipped": False}
            return self._finish(job, res, seen_set, pending)
        floor = now - timedelta(days=lim["max_days"])
        s, e = _dt(pv.get("start")), _dt(pv.get("end"))
        win = {"near": (max(s, floor), e) if s and e and e > max(s, floor) else None, "far": None, "older_skipped": False}
        far = pv.get("far") or []
        if len(far) == 2 and _dt(far[0]) and _dt(far[1]) and any(r.get("far") for r in unread):
            win["far"] = (_dt(far[0]), _dt(far[1]))
        job.update(win=win, scope=4, only_near={r["id"] for r in unread if not r.get("far")},
                   only_far={r["id"] for r in unread if r.get("far")})
        self._spawn(job)
        return []

    # -- 每一圈 --
    def tick(self, seen_set, pending):
        t = self.clock()
        if t - self.prev_tick >= SLEEP_JUMP_S:
            woke = self.now() - timedelta(seconds=t - self.prev_tick)
            self.owed = min(self.owed, woke) if self.owed else woke
        self.prev_tick = t
        written = []
        try:
            if not enabled():
                self._beat()
                if os.path.exists(_p("request.json")):
                    self._drop("request.json")
                return []
            lim = limits()
            if self.job is None:
                if not self.auto_done:
                    self.auto_done, self.owed = True, None
                    down = self.started - self.last_stop if self.last_stop else None
                    if down is not None and down < timedelta(minutes=lim["min_gap_min"]):
                        self.check_end = self.now()
                        self._log("不用补：空档太短")          # 开关是过了很久才打开的也一样，看的是停了多久
                    else:
                        self._auto(self.last_stop, lim, min_gap_min=0 if down is not None else None)
                elif self.owed:
                    since, self.owed = self.owed, None
                    self._auto(since, lim)
                elif os.path.exists(_p("request.json")):
                    written += self._take_request(seen_set, pending)
                elif lim["recheck_min"] > 0:
                    self._recheck(lim)
            self._beat()
            while True:
                try:
                    job, res = self.ready.get_nowait()
                except queue.Empty:
                    break
                self.job = None
                self._drop("progress.json")
                written += self._finish(job, res, seen_set, pending)
        except Exception as ex:
            self.job = None
            self._log(f"出错：{ex!r}"[:300])
        return written

    def _auto(self, since, lim, min_gap_min=None):
        now = self.now()
        gap = lim["min_gap_min"] if min_gap_min is None else min_gap_min
        win = windows(now, since, None, lim["max_days"], lim["far_days"], min_gap_min=gap)
        self.check_end = now
        if not win["near"]:
            self._log("不用补：" + win["why"])
            return
        host = self._host_fill()
        if host:                                  # 监听程序自己会补收的那段让给它，这里只管更早的
            cut = now - timedelta(seconds=host) + timedelta(minutes=HOST_OVERLAP_MIN)
            if win["near"][0] >= cut:
                self._log("不用补：这段空档监听程序自己会补收")
                return
            win["near"] = (win["near"][0], min(win["near"][1], cut))
        self._log(f"从 {_str(win['near'][0])} 补到现在" + ("，三天以前的只补找我的" if win["far"] else ""))
        self._spawn({"mode": "auto", "dry": False, "win": win})

    def _recheck(self, lim):
        now = self.now()
        if self.check_end is None:
            self.check_end = now
        if now - self.check_end < timedelta(minutes=lim["recheck_min"]):
            return
        start = self.check_end - timedelta(minutes=MARGIN_MIN)
        self.check_end = now
        self._spawn({"mode": "recheck", "dry": False,
                     "win": {"near": (start, now), "far": None, "older_skipped": False}})


def attach(mon, cfg, my_names, deps=None):
    """监听程序启动时调一次。出了任何问题都返回一个什么都不做的东西，不能拖垮监听。"""
    try:
        return Runner(mon, cfg, my_names, deps)
    except Exception as ex:
        try:
            mon.log(f"[补消息] 没接上：{ex!r}"[:300])
        except Exception:
            pass
        return _Nothing()


class _Nothing:
    def tick(self, seen_set, pending):
        return []


# ---------- 面板的接口 ----------
def _off():
    return 200, {"ok": False, "enabled": False, "msg": OFF_MSG}


def _alive():
    t = _dt(store.load_json(_p("alive.json"), {}).get("t"))
    return bool(t and datetime.now() - t <= timedelta(seconds=ALIVE_FRESH_S))


def _busy():
    """正在读的进度。监听程序没在跑、或者进度很久没动，就当作没有在读。"""
    prog = store.load_json(_p("progress.json"), None)
    t = _dt(prog.get("t")) if isinstance(prog, dict) else None
    if not t or not _alive() or datetime.now() - t > timedelta(seconds=LIST_TIMEOUT_S + READ_TIMEOUT_S + 120):
        return None
    return prog


def _public_rows(rows):
    return [{k: r.get(k) for k in ("key", "name", "type", "tier", "far", "at", "read", "complete", "total", "new", "req", "why")}
            for r in rows if isinstance(r, dict)]


def status():
    st = store.load_json(_p("state.json"), {})
    lim = limits()
    st = st if isinstance(st, dict) else {}
    beat = store.load_json(_p("alive.json"), {})
    host = beat.get("host_fill_sec") if isinstance(beat, dict) else 0
    return {"ok": True, "enabled": True, "alive": _alive(), "host_fill_hours": round((host or 0) / 3600, 1),
            "last": st.get("last"), "looked": st.get("looked"),
            "notice": st.get("notice"), "busy": _busy(), "waiting": os.path.exists(_p("request.json")),
            "max_days": lim["max_days"], "far_days": lim["far_days"], "tiers": {str(k): v for k, v in TIER_NAMES.items()}}


def preview():
    pv = store.load_json(_p("preview.json"), None)
    if not isinstance(pv, dict):
        return None
    lim = limits()
    made = _dt(pv.get("t"))
    left = None
    if pv.get("cached") and made:
        left = int((made + timedelta(minutes=lim["preview_keep_min"]) - datetime.now()).total_seconds())
        if left <= 0:
            return {"id": pv.get("id"), "expired": True, "rows": []}
    return {"id": pv.get("id"), "t": pv.get("t"), "cached": bool(pv.get("cached")), "expires_in": left, "expired": False,
            "start": pv.get("start"), "end": pv.get("end"), "far": pv.get("far"), "rows": _public_rows(pv.get("rows") or [])}


def _submit(req):
    if os.path.exists(_p("request.json")) or _busy():
        return 200, {"ok": False, "enabled": True, "msg": "上一个还在处理，等它做完"}
    if not _alive():
        return 200, {"ok": False, "enabled": True, "msg": "监听程序没有在跑，补不了"}
    store.save_json(_p("request.json"), dict(req, t=datetime.now().strftime(FMT)))
    return 200, {"ok": True, "enabled": True, "msg": "已经交给监听程序"}


@extend.route("GET", "/api/x/backfill/status")
def api_status(query, body):
    if not enabled():
        return _off()
    return 200, status()


@extend.route("GET", "/api/x/backfill/preview")
def api_preview(query, body):
    if not enabled():
        return _off()
    return 200, {"ok": True, "enabled": True, "preview": preview()}


@extend.route("POST", "/api/x/backfill/request")
def api_request(query, body):
    if not enabled():
        return _off()
    kind = str(body.get("kind") or "")
    if kind not in ("preview", "run"):
        return 200, {"ok": False, "enabled": True, "msg": "不认识的请求"}
    req = {"kind": kind, "far": bool(body.get("far"))}
    if body.get("since") == "stop":
        req["since"] = "stop"
    else:
        try:
            days = int(body.get("days") or 0)
        except (TypeError, ValueError):
            days = 0
        if not 1 <= days <= limits()["max_days"]:
            return 200, {"ok": False, "enabled": True, "msg": f"往回的天数要在 1 到 {limits()['max_days']} 之间"}
        req["days"] = days
    return _submit(req)


@extend.route("POST", "/api/x/backfill/apply")
def api_apply(query, body):
    if not enabled():
        return _off()
    convs = [str(c) for c in (body.get("convs") if isinstance(body.get("convs"), list) else []) if str(c).strip()]
    if not convs:
        return 200, {"ok": False, "enabled": True, "msg": "还没有选会话"}
    pv = preview()
    if not pv or pv.get("expired") or pv.get("id") != body.get("id"):
        return 200, {"ok": False, "enabled": True, "msg": "清单过期了，请重新看一遍"}
    known = {r["key"] for r in pv["rows"]}
    if not set(convs) <= known:
        return 200, {"ok": False, "enabled": True, "msg": "选的会话不在清单里，请重新看一遍"}
    return _submit({"kind": "apply", "id": pv["id"], "convs": convs})
