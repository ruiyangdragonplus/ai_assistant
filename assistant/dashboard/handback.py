"""接管与交还：使用者在桌面对话里接着做的事，做完以后明确地「交还」，助手复核一次、发一张卡片。

- handback.explicit（默认关）：打开后，助手不再靠「对话停下来了」推断处理完，只认交还动作。
  关着时这个模块对现有行为没有任何影响。
- 同一条在回到处理中之前交还两次：只复核一次、只发一张卡片。
- 复核和发卡片都经 deps 注入。默认的复核用桌面续接已有的判断；默认的卡片没有接上，不发。

注意：这个模块被 deskwork 引入，所以这里不能在顶层引入 deskwork。
"""
import time

import conf
import extend
import store

STATE_NAME = "handback.json"
KEEP = 200

conf.define("handback.explicit", False, scope="personal", label="只认明确的交还",
            help="打开后，你在桌面对话里接着做的事，助手不再靠「对话停下来了」推断处理完，要等你点交还。")


def explicit_only():
    return bool(conf.get("handback.explicit"))


def _load():
    st = store.load_json(store.path(STATE_NAME), {})
    return st if isinstance(st, dict) else {}


def _save(st):
    for k in sorted(st, key=lambda k: st[k].get("ts") or 0)[:-KEEP]:
        st.pop(k, None)
    store.save_json(store.path(STATE_NAME), st)


def _stamp(item):
    """这一段处理的记号：同一条跟踪每次重新开始处理，记号都不同"""
    return str(item.get("started") or item.get("opened_ts") or "")


def handed(item):
    """这一条（当前这一段）是不是已经交还过"""
    rec = _load().get(str(item.get("id") or ""))
    return bool(rec) and rec.get("stamp") == _stamp(item)


def _items():
    import deskwork
    return deskwork.S["items"]


def _default_recheck(item):
    """这件事是不是还开着：用桌面续接已有的判断。不知道就如实说不知道。"""
    import deskwork
    fn = deskwork.HOOKS.get("still_open")
    got = fn(item) if callable(fn) else None
    if got is False:
        return {"done": True, "summary": "已经不在待处理里了"}
    if got is True:
        return {"done": False, "summary": "还在待处理里，交还后由助手接着跟"}
    return {"done": None, "summary": "看不出这件事现在的状态"}


def _default_finish(item):
    import deskwork
    return deskwork.finish(item["id"], True)


def _default_card(item, check):
    return False, "卡片还没有接上，没有发"


def hand_back(did, deps=None):
    """交还一条桌面处理。返回 (ok, msg)。"""
    deps = deps or {}
    items = deps["items"]() if callable(deps.get("items")) else _items()
    item = items.get(str(did or ""))
    if not item or item.get("status") not in ("working", "confirm"):
        return False, "这一条现在不在桌面处理中"
    st = _load()
    old = st.get(item["id"])
    if old and old.get("stamp") == _stamp(item):
        return True, "已经交还过了：" + str(old.get("summary") or "")
    try:
        check = (deps.get("recheck") or _default_recheck)(item)
        check = check if isinstance(check, dict) else {"done": None, "summary": ""}
    except Exception as ex:
        extend.note_error("handback:recheck", ex)
        return False, f"复核出错，没有交还：{ex!r}"[:300]
    try:
        sent = (deps.get("card") or _default_card)(item, check)
        card_ok, card_msg = (bool(sent[0]), str(sent[1])) if isinstance(sent, tuple) and len(sent) == 2 else (bool(sent), "")
    except Exception as ex:
        extend.note_error("handback:card", ex)
        card_ok, card_msg = False, f"卡片没有发出去：{ex!r}"[:200]
    st[item["id"]] = {"ts": time.time(), "stamp": _stamp(item), "done": check.get("done"),
                      "summary": str(check.get("summary") or "")[:300], "card": card_ok, "card_msg": card_msg[:200]}
    _save(st)
    if check.get("done") is True:            # 复核确认做完了：直接结束这条跟踪，不再让使用者确认第二次
        try:
            (deps.get("finish") or _default_finish)(item)
        except Exception as ex:
            extend.note_error("handback:finish", ex)
    return True, "已交还。" + str(check.get("summary") or "")


def state():
    try:
        live = [i for i in _items().values() if i.get("status") in ("working", "confirm")]
    except Exception as ex:
        extend.note_error("handback:state", ex)
        live = []
    return {"explicit": explicit_only(),
            "items": [{"id": i.get("id"), "title": str(i.get("title") or "")[:80], "project": i.get("project") or "",
                       "status": i.get("status"), "handed": handed(i)} for i in live]}


@extend.route("GET", "/api/x/handback")
def api_state(query, body):
    return 200, dict(state(), ok=True)


@extend.route("POST", "/api/x/handback")
def api_hand_back(query, body):
    ok, msg = hand_back(body.get("id"))
    return 200, {"ok": ok, "msg": msg}
