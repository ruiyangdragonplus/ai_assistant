"""回复策略：经助手发给别人的消息一律带标识；每种消息按档位决定不处理、起草待确认还是自动发。

- 标识是安全底线，没有开关：mark() 在所有对外发送的出口调用。文案可以改，但不能为空。
- 消息类型五种、每种最高能设到哪一档，写死在这里；配置只能在这个范围里选。
- 类型由模型判断（注入的函数，只读、不带工具）。没有注入、出错、返回的不认识：都按最严的一类算。
"""
import conf
import extend

TYPES = ("ack", "fact_notice", "fact_answer", "closure", "judgement")
TYPE_NAMES = {"ack": "收到回执", "fact_notice": "事实通知", "fact_answer": "事实问答、进度答复",
              "closure": "需求闭环回复", "judgement": "涉及判断、承诺、拒绝的回复"}
TIERS = ("off", "draft", "auto")                    # 顺序即从严到松
TIER_NAMES = {"off": "不处理", "draft": "起草待确认", "auto": "自动发"}
MAX_TIER = {"ack": "auto", "fact_notice": "auto", "fact_answer": "draft", "closure": "draft", "judgement": "draft"}
STRICTEST = "judgement"
ACTIONS = {"off": "skip", "draft": "draft", "auto": "send"}
DEFAULT_MARKER = "（本消息由 AI 代发）"


def _not_blank(v):
    return "" if v.strip() else "标识不能为空：经助手发出的消息必须带标识"


conf.define("reply.marker", DEFAULT_MARKER, scope="personal", check=_not_blank, label="消息标识",
            help="经助手发给别人的消息，末尾都会另起一行带上它。可以改文案，不能去掉。")
for _t in TYPES:
    _allowed = list(TIERS[:TIERS.index(MAX_TIER[_t]) + 1])
    conf.define("reply.tier." + _t, "draft", scope="project", kind="choice", choices=_allowed,
                label="回复档位：" + TYPE_NAMES[_t],
                help="这类消息最高只能设到「" + TIER_NAMES[MAX_TIER[_t]] + "」。")


def marker():
    m = str(conf.get("reply.marker") or "").strip()
    return m or DEFAULT_MARKER


def mark(text):
    """末尾另起一行加上标识。已经以标识结尾的不重复加；空文字原样返回。"""
    body = str(text or "").rstrip()
    if not body:
        return str(text or "")
    m = marker()
    return body if body.endswith(m) else body + "\n" + m


def tier(msg_type, project=None):
    """这类消息现在的档位：配置的值和最高档位里更严的那个。"""
    t = msg_type if msg_type in TYPES else STRICTEST
    got = conf.get("reply.tier." + t, project=project)
    got = got if got in TIERS else "draft"
    return TIERS[min(TIERS.index(got), TIERS.index(MAX_TIER[t]))]


def classify(draft, context=None, deps=None):
    fn = (deps or {}).get("classify")
    if not callable(fn):
        return STRICTEST
    try:
        got = fn(str(draft or ""), context or {})
    except Exception as ex:
        extend.note_error("replypolicy:classify", ex)
        return STRICTEST
    return got if got in TYPES else STRICTEST


def decide(draft, project=None, context=None, deps=None):
    t = classify(draft, context, deps)
    lv = tier(t, project)
    return {"type": t, "type_name": TYPE_NAMES[t], "tier": lv, "tier_name": TIER_NAMES[lv], "action": ACTIONS[lv],
            "text": mark(draft)}


@extend.route("GET", "/api/x/reply/policy")
def api_policy(query, body):
    project = str(query.get("project") or "").strip() or None
    return 200, {"ok": True, "marker": marker(),
                 "types": [{"type": t, "name": TYPE_NAMES[t], "tier": tier(t, project), "max": MAX_TIER[t]} for t in TYPES],
                 "tiers": TIER_NAMES}
