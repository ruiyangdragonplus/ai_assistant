"""新模块测试的公共准备：把 dashboard 加进导入路径，并给每个测试类一个独立的临时数据目录。"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))


class DataDirCase(unittest.TestCase):
    """每个用例一个全新的数据目录；用例结束后恢复原来的环境变量。"""

    def setUp(self):
        self._old = os.environ.get("CSM_ASSISTANT_DATA")
        self.data = tempfile.mkdtemp(prefix="csm-x-")
        os.environ["CSM_ASSISTANT_DATA"] = self.data
        import conf
        conf._cache.clear()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("CSM_ASSISTANT_DATA", None)
        else:
            os.environ["CSM_ASSISTANT_DATA"] = self._old
        shutil.rmtree(self.data, ignore_errors=True)
