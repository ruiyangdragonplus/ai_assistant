"""数据目录下的公用存取：路径、原子写 JSON、追加和续读 JSONL。

现有模块各有一份同样的写法，不去动它们；新模块统一用这一份。
路径每次调用时现算，测试里改环境变量 CSM_ASSISTANT_DATA 就能换目录。
"""
import json
import os
import re
import threading

import platform_compat

_locks = {}
_locks_guard = threading.Lock()


def data_dir():
    return platform_compat.default_data_dir()


def path(*parts):
    return os.path.join(data_dir(), *parts)


def safe_name(name):
    """把任意文字变成能当文件名的形式（项目名做文件名时用）。原名另存在文件内容里。"""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or "").strip())
    s = s.strip(". ")
    return s or "_"


def _lock_of(p):
    key = os.path.normcase(os.path.abspath(p))
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(p, obj):
    """先写临时文件再替换，写到一半断电不会留下半个文件。"""
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    with _lock_of(p):
        tmp = f"{p}.tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)


def append_jsonl(p, rec):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with _lock_of(p):
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(line)


def read_jsonl(p, offset=0):
    """从字节偏移 offset 续读，返回 (记录列表, 新偏移)。

    坏行跳过；末尾没有换行的半行不读，留到下次（另一个线程可能正写到一半）。
    文件比 offset 短（被清空或换了文件）时从头读。
    """
    try:
        size = os.path.getsize(p)
    except OSError:
        return [], 0
    if offset > size:
        offset = 0
    out = []
    with open(p, "rb") as f:
        f.seek(offset)
        buf = f.read()
    end = buf.rfind(b"\n")
    if end < 0:
        return [], offset
    for raw in buf[:end].split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out, offset + end + 1
