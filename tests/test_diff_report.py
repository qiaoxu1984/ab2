"""差异详情页与飞书链接的单元测试（标准库 unittest）。"""

import json
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from agent.config import AgentConfig
from agent.executor import diff_report_enabled
from agent.notify import build_feishu_text
from manager.db import Database
from shared.report import build_diff_report


class DiffReportRenderTests(unittest.TestCase):
    """覆盖差异页分节、计数和 HTML 转义。"""

    def test_report_contains_sections_and_escapes_html(self) -> None:
        page = build_diff_report(
            "demo", "Android Release", "dev/9-2-26", "aaaa1111", "bbbb2222",
            "1. <script>alert(1)</script>", "abc <b>bold</b>", "3 files changed, 10 insertions(+)", "提示 & 备注", 3,
        )
        self.assertIn("AB2 差异说明", page)
        self.assertIn("共 3 个提交", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", page)
        self.assertIn("提示 &amp; 备注", page)

    def test_report_marks_missing_summary(self) -> None:
        page = build_diff_report("demo", "ch", "dev/9-2-26", "", "", "", "c1 09-20 张三 提交")
        self.assertIn("（未生成 AI 概括）", page)


class FeishuReportLinkTests(unittest.TestCase):
    """覆盖飞书消息中的差异详情链接。"""

    def test_message_includes_report_url(self) -> None:
        text = build_feishu_text(
            "success", "demo", "Android Release", "dev/9-2-26", "abc", 1.0,
            report_url="http://172.18.67.71:8000/reports/abc123-diff.html",
        )
        self.assertIn("差异详情：http://172.18.67.71:8000/reports/abc123-diff.html", text)

    def test_message_without_report_url_omits_link(self) -> None:
        text = build_feishu_text("success", "demo", "Android Release", "dev/9-2-26", "abc", 1.0)
        self.assertNotIn("差异详情：", text)


class DiffReportStoreTests(unittest.TestCase):
    """覆盖 Manager 差异页落库。"""

    def test_apply_event_stores_diff_report(self) -> None:
        db = Database(":memory:")
        try:
            db.apply_event({"kind": "diff_report", "task_id": "t1", "sequence": 1, "html": "<h1>差异</h1>"})
            row = db.connection.execute("SELECT html FROM diff_reports WHERE task_id=?", ("t1",)).fetchone()
            self.assertEqual(row["html"], "<h1>差异</h1>")
        finally:
            db.connection.close()


class DiffReportSwitchTests(unittest.TestCase):
    """覆盖差异说明的渠道开关：release 默认开，dev（测试）默认关。"""

    def test_release_channel_defaults_on(self) -> None:
        """正式渠道不写字段时保持原有行为，默认生成差异说明。"""
        self.assertTrue(diff_report_enabled({"switch_to": "android_release"}))
        self.assertTrue(diff_report_enabled({"switch_to": "openharmony_release"}))

    def test_release_channel_can_be_switched_off(self) -> None:
        """正式渠道显式关闭后不再采集差异。"""
        self.assertFalse(diff_report_enabled({"switch_to": "android_release", "diff_report": False}))

    def test_test_channel_defaults_off(self) -> None:
        """测试（dev）渠道默认不采集，保持原有的“不调用 AI”行为。"""
        self.assertFalse(diff_report_enabled({"switch_to": "android_dev"}))
        self.assertFalse(diff_report_enabled({"switch_to": "ios_dev"}))

    def test_test_channel_can_be_switched_on(self) -> None:
        """测试（dev）渠道打开开关后生成差异说明。"""
        self.assertTrue(diff_report_enabled({"switch_to": "android_dev", "diff_report": True}))


class DiffReportConfigTests(unittest.TestCase):
    """覆盖 Agent 配置保存时对差异说明开关的校验。"""

    def setUp(self) -> None:
        """每个用例使用独立的临时配置文件。"""
        self.temp = Path(tempfile.gettempdir()) / f"ab2-diff-switch-{uuid.uuid4().hex}"
        self.temp.mkdir()
        self.config = AgentConfig(str(self.temp / "agent.json"))
        self.base = {
            "id": "p1", "name": "demo", "path": str(self.temp / "project"), "unity_path": "Unity",
            "log_path": "log",
            "channels": [{"name": "android_dev", "platform": "Android", "switch_to": "android_dev",
                          "branch_filter": "all_dev", "build_method": "HLS_Editor.ExportEditor.BuildFromAB2"}],
        }

    def tearDown(self) -> None:
        """清理临时目录。"""
        shutil.rmtree(self.temp, ignore_errors=True)

    def test_switch_is_saved(self) -> None:
        """测试渠道打开开关后会写入配置文件。"""
        channel = {**self.base["channels"][0], "diff_report": True}
        self.config.save_project({**self.base, "channels": [channel]})
        saved = json.loads(Path(self.config.path).read_text(encoding="utf-8"))["projects"][0]
        self.assertTrue(saved["channels"][0]["diff_report"])

    def test_non_boolean_switch_is_rejected(self) -> None:
        """开关必须是真正的布尔值，避免 "true" 字符串被当成真值。"""
        channel = {**self.base["channels"][0], "diff_report": "true"}
        with self.assertRaises(ValueError):
            self.config.save_project({**self.base, "channels": [channel]})


if __name__ == "__main__":
    unittest.main()
