import importlib.util
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import ModuleType
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "strands_agent" / "time_tools.py"


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 5, 2, 14, 30, 0, tzinfo=tz)


class TimeToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("time_tools_module", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)

        fake_strands = ModuleType("strands")
        fake_strands.tool = lambda func: func

        original_strands = sys.modules.get("strands")
        sys.modules["strands"] = fake_strands
        try:
            spec.loader.exec_module(module)
        finally:
            if original_strands is None:
                del sys.modules["strands"]
            else:
                sys.modules["strands"] = original_strands
        cls.time_tools = module

    def setUp(self):
        os.environ["AGENT_TIMEZONE"] = "Asia/Tokyo"

    def test_get_current_datetime_returns_japanese_fields(self):
        tool_fn = self.time_tools.build_time_tools()[0]

        with patch.object(self.time_tools, "datetime", FixedDateTime):
            result = tool_fn()

        self.assertEqual(result["timezone"], "Asia/Tokyo")
        self.assertEqual(result["date"], "2026-05-02")
        self.assertEqual(result["time"], "14:30:00")
        self.assertEqual(result["weekday"], "土曜日")
        self.assertIn("2026年5月2日", result["formatted"])
        self.assertIn("14:30", result["formatted"])


if __name__ == "__main__":
    unittest.main()
