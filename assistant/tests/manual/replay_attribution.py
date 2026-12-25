"""消息归属的验收回放：在真实数据的副本上看「判为需要处理的消息」是不是一条都没丢。手动运行，不属于自动测试。

用法：python assistant/tests/manual/replay_attribution.py <数据目录>

做的事：把数据目录里的事件、研判结果、处理状态、项目配置、识图结果、监听配置、身份信息复制到临时目录
（只复制 COPY 里这几个文件，凭证等其他文件一律不碰），在副本上生成需求列表，然后假设打开了
「保留未归属的消息」开关，统计：
主列表里有几件、未归属分组里有几件、两边都不在的有几条。最后一个数必须是 0。
只输出数量和项目名，不输出消息内容。不改动原数据目录，不调用模型，不访问网络。
"""
import json
import os
import shutil
import sys
import tempfile
from unittest import mock

COPY = ("logs/events.jsonl", "ai_reqs.json", "state.json", "projects.json", "img_desc.json", "config.json", "profile.json")


def main(src):
    work = tempfile.mkdtemp(prefix="replay-attribution-")
    for rel in COPY:
        a, b = os.path.join(src, *rel.split("/")), os.path.join(work, *rel.split("/"))
        if os.path.exists(a):
            os.makedirs(os.path.dirname(b), exist_ok=True)
            shutil.copyfile(a, b)
    os.environ["CSM_ASSISTANT_DATA"] = work
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "dashboard")))
    import attribution
    import autorun
    import refine
    import server

    refine.load()
    try:                                    # 规则粗筛要知道「我是谁」；正式运行时来自钉钉登录状态，这里从身份信息里取，不调用外部命令
        with open(os.path.join(work, "profile.json"), encoding="utf-8") as f:
            prof = json.load(f)
    except Exception:
        prof = {}
    refine.set_me([prof.get("user_name") or "我"] + list(prof.get("aliases") or []))
    server.collect_messages()
    reqs = server.data.get("requirements") or []
    mine = set(server.my_projects())
    verdicts, _ = refine.snapshot()
    with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": True}):
        un = attribution.payload(reqs, mine)

    todo = [r for r in reqs if r.get("show") and not r.get("handled")]          # 判为需要处理、还没处理的
    in_main = {r["message_id"] for r in todo if (r.get("project") or "") in mine}
    in_un = {mid for it in un["items"] for mid in it["ids"]}
    lost = {r["message_id"] for r in todo} - in_main - in_un

    print(f"研判结果 {len(verdicts)} 条，其中判为需要处理 {sum(1 for v in verdicts.values() if v.get('is_req'))} 条")
    print(f"需求列表 {len(reqs)} 条，其中需要处理且未处理 {len(todo)} 条")
    print(f"  主列表（已登记项目）：{len(in_main)} 条消息")
    print(f"  未归属分组：{len(in_un)} 条消息，合成 {len(un['items'])} 件")
    tags = {}
    for it in un["items"]:
        t = tags.setdefault((it["tag"], it["project"]), [0, 0])
        t[0] += 1
        t[1] += len(it["ids"])
    for (tag, proj), (n, m) in sorted(tags.items(), key=lambda kv: -kv[1][1]):
        print(f"    {tag:<13}{proj or '（认不出项目）':<20}{n} 件 / {m} 条（按每件的代表消息归类）")
    print(f"  两边都不在：{len(lost)} 条" + ("" if not lost else "  ← 有消息丢了，不通过"))
    shutil.rmtree(work, ignore_errors=True)
    return 1 if lost else 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        sys.exit(__doc__)
    sys.exit(main(os.path.abspath(sys.argv[1])))
