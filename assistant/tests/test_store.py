"""公用存取：原子写、追加、从偏移续读。"""
import json
import os
import threading

from _xenv import DataDirCase
import store


class TestStore(DataDirCase):
    def test_path_follows_env_at_call_time(self):
        self.assertEqual(store.path("a", "b.json"), os.path.join(self.data, "a", "b.json"))

    def test_json_roundtrip_creates_dirs_and_leaves_no_tmp(self):
        p = store.path("deep", "er", "x.json")
        store.save_json(p, {"名字": "值", "n": 1})
        self.assertEqual(store.load_json(p, None), {"名字": "值", "n": 1})
        self.assertEqual(os.listdir(os.path.dirname(p)), ["x.json"])

    def test_load_json_returns_default_on_missing_or_broken(self):
        self.assertEqual(store.load_json(store.path("no.json"), {"d": 1}), {"d": 1})
        p = store.path("bad.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{坏的")
        self.assertEqual(store.load_json(p, []), [])

    def test_jsonl_append_and_resume_from_offset(self):
        p = store.path("log", "a.jsonl")
        store.append_jsonl(p, {"i": 1})
        store.append_jsonl(p, {"i": 2, "文": "字"})
        recs, off = store.read_jsonl(p)
        self.assertEqual([r["i"] for r in recs], [1, 2])
        store.append_jsonl(p, {"i": 3})
        recs2, off2 = store.read_jsonl(p, off)
        self.assertEqual([r["i"] for r in recs2], [3])
        self.assertEqual(store.read_jsonl(p, off2), ([], off2))

    def test_jsonl_skips_bad_lines_and_holds_back_partial_tail(self):
        p = store.path("b.jsonl")
        with open(p, "wb") as f:
            f.write(b'{"i":1}\nnot json\n[1,2]\n{"i":2}\n{"i":3')
        recs, off = store.read_jsonl(p)
        self.assertEqual([r["i"] for r in recs], [1, 2])
        with open(p, "ab") as f:
            f.write(b"}\n")
        recs2, _ = store.read_jsonl(p, off)
        self.assertEqual([r["i"] for r in recs2], [3])

    def test_jsonl_restarts_when_file_shrank(self):
        p = store.path("c.jsonl")
        store.append_jsonl(p, {"i": 1})
        recs, _ = store.read_jsonl(p, 10 ** 6)
        self.assertEqual([r["i"] for r in recs], [1])
        self.assertEqual(store.read_jsonl(store.path("none.jsonl"), 5), ([], 0))

    def test_concurrent_appends_keep_every_line_whole(self):
        p = store.path("d.jsonl")
        ths = [threading.Thread(target=lambda k=k: [store.append_jsonl(p, {"k": k, "j": j}) for j in range(50)])
               for k in range(8)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        with open(p, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 400)
        self.assertEqual(len({(r["k"], r["j"]) for r in map(json.loads, lines)}), 400)

    def test_safe_name(self):
        self.assertEqual(store.safe_name('a/b:c*?"<>|'), "a_b_c______")
        self.assertEqual(store.safe_name("  .. "), "_")
        self.assertEqual(store.safe_name("项目 A"), "项目 A")
