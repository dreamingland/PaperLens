from __future__ import annotations

import os
import shutil
import tempfile

# 必须在任何 app.* 导入之前设置：app.config 在导入时读取 PAPERLENS_DATA_DIR。
# 所有测试因此使用独立临时数据目录，不会触碰真实的 paperlens/data。
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="paperlens-test-")
os.environ["PAPERLENS_DATA_DIR"] = _TEST_DATA_DIR
# 禁用 DBLP 索引的后台自动下载：测试绝不发起网络下载。
os.environ["PAPERLENS_DBLP_AUTO_REFRESH"] = "0"


def pytest_sessionfinish(session, exitstatus):  # noqa: ANN001 - pytest hook
    shutil.rmtree(_TEST_DATA_DIR, ignore_errors=True)
