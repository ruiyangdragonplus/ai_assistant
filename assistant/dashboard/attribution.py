"""消息归属：判为需要处理、但项目没有登记或认不出的消息，放进「未归属」分组并照常提醒，不再丢掉。

判断一条消息归谁时依次看三层（顺序写死）：
  1. 别人单聊发来的问题或请求：默认归使用者。
  2. 匹配到某个职能型角色：归使用者，不论项目是否登记。角色是个人层的配置（档案页里填），没填就不命中。
     现在只做「识别线索直接出现在消息里」这一级；让模型判断是否属于某个职能，要改研判提示词，另做。
  3. 属于某个项目：项目登记了就进主列表，没登记或认不出就进「未归属」。

整个功能由 keep_unassigned 开关控制，默认关闭，关闭时各函数的返回值让调用方的行为与没有本模块时一样。
"""

DIRECT_KIND = "all-direct"      # 消息监听给单聊消息打的类型（见 monitor_dws.py）
NOTIFY_PREFIX = "【未归属】"
ROLE_PREFIX = "职能："
TITLE_LEN = 52                  # 没有提炼标题时，截取原文开头这么多字当标题


def options():
    """本模块的开关。每次调用现读引擎设置，改完设置不用重启。以后换配置来源只改这里。"""
    import autorun       # 放在函数里：autorun 很重，且避免模块之间循环引入
    st = autorun.S.get("settings") or {}
    return {"keep_unassigned": bool(st.get("keep_unassigned"))}


def decide(req, mine):
    """一条判为需要处理的消息进哪个分组。
    返回 {"bucket": "project" | "unassigned", "tag": "" | "direct" | "职能：<名称>" | "unregistered" | "unknown"}。
    命中职能时另带 "role": 名称。职能的 tag 直接是给人看的文字，面板原样显示。"""
    proj = (req.get("project") or "").strip()
    if proj and proj in mine:                       # 项目已登记：与原来一样进主列表
        return {"bucket": "project", "tag": ""}
    if req.get("kind") == DIRECT_KIND:              # 第一层：单聊
        return {"bucket": "unassigned", "tag": "direct"}
    role = match_role(req)                          # 第二层：职能型角色
    if role:
        return {"bucket": "unassigned", "tag": ROLE_PREFIX + role, "role": role}
    return {"bucket": "unassigned", "tag": "unregistered" if proj else "unknown"}     # 第三层：项目


def match_role(req):
    """消息里直接出现了某个职能的识别线索，就归这个职能。返回职能名称，没命中返回空串。
    职能可以限定适用的项目；消息认不出项目时不受这个限制。"""
    try:
        import archive      # noqa: F401  登记 roles 这个配置项
        import conf
        roles = conf.get("roles") or []
    except Exception:
        return ""
    proj = (req.get("project") or "").strip()
    text = " ".join(str(req.get(k) or "") for k in ("clean_content", "content")).lower() + " " + _title(req).lower()
    for r in roles:
        scope = [p for p in r.get("projects") or [] if p]
        if scope and proj and proj not in scope:
            continue
        if any(k.strip().lower() in text for k in r.get("keywords") or [] if k.strip()):
            return str(r.get("name") or "").strip()
    return ""


def _title(req):
    ai = req.get("ai") or {}
    ai = {**ai, **(ai.get("merged") or {})}
    return ai.get("title") or (req.get("clean_content") or req.get("content") or "")[:TITLE_LEN]


def payload(requirements, mine):
    """给面板和日报：未归属的需求，同一件事的多条消息合成一项。开关关闭时 items 为空。
    requirements 是 server 的需求列表（每项带 show / handled / project / kind / req_root），mine 是已登记项目名的集合。"""
    out = {"enabled": options()["keep_unassigned"], "items": [], "by_project": {}}
    if not out["enabled"]:
        return out
    mine = set(mine or [])
    groups = {}
    for r in requirements or []:
        if not r.get("show") or r.get("handled"):       # 判为不需要处理的、已经处理的都不算
            continue
        d = decide(r, mine)
        if d["bucket"] != "unassigned":
            continue
        groups.setdefault(r.get("req_root") or r.get("message_id"), []).append((r, d["tag"]))
    for root, pairs in groups.items():
        pairs.sort(key=lambda p: p[0].get("when") or "")
        lead, tag = next((p for p in pairs if ((p[0].get("ai") or {}).get("title"))), pairs[0])
        out["items"].append({
            "root": root, "message_id": lead.get("message_id"), "ids": [p[0].get("message_id") for p in pairs],
            "tag": tag, "project": (lead.get("project") or "").strip(),
            "chat": lead.get("chat") or "", "sender": lead.get("sender") or "",
            "when": pairs[-1][0].get("when") or "", "title": _title(lead),
        })
    out["items"].sort(key=lambda it: it["when"], reverse=True)              # 新的在前
    out["items"].sort(key=lambda it: 0 if it["tag"] == "direct" else 1 if it["tag"].startswith(ROLE_PREFIX) else 2)
    # 上面一行：单聊排最前，其次是命中职能的（稳定排序，同一档里仍按时间）
    for it in out["items"]:
        if it["tag"] == "unregistered":
            out["by_project"][it["project"]] = out["by_project"].get(it["project"], 0) + 1
    return out


def keeps(event, verdict):
    """研判循环用：这条消息的项目不在已登记项目里时，要不要留下来照常提醒。
    event 现在用不上，留给第二层（职能型角色）判断。"""
    return bool(options()["keep_unassigned"] and verdict and verdict.get("is_req"))


def notify_view(verdict):
    """给提醒用的判定副本：标题带「未归属」前缀。不改原对象"""
    v = dict(verdict or {})
    title = v.get("title") or ""
    if not title.startswith(NOTIFY_PREFIX):
        v["title"] = NOTIFY_PREFIX + title
    return v


def judge_hint(me):
    """开关打开时给研判提示词的判定段加的一条（带行首的「- 」和行尾换行）；关闭时返回空串，提示词与原来逐字相同"""
    if not options()["keep_unassigned"]:
        return ""
    return (f"- 单聊里对方直接向{me}提出的问题或请求，按需要处理判 true，不因为项目不在画像里判 false；"
            f"项目不确定就把 project 留空。单聊里的闲聊、通知、无需动作的信息同步仍然判 false。\n")


def digest_lines(requirements, mine):
    """晨报 / 日报里多出来的行：开关打开且有未归属的消息时是一行，否则是空列表。mine 为 None 表示日报没按项目过滤，不算"""
    if mine is None:
        return []
    n = len(payload(requirements, mine)["items"])
    return [f"• 未归属：{n} 条（项目未登记或认不出，在「今日待办」里看）"] if n else []
