from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

from strands import tool


DEFAULT_TIMEZONE = "Asia/Tokyo"
JAPANESE_WEEKDAYS = ["月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日"]


def agent_timezone() -> str:
    return os.environ.get("AGENT_TIMEZONE", DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE


def build_time_tools() -> list:
    @tool
    def get_current_datetime() -> dict:
        """Get the current date and time for the assistant timezone."""
        now = datetime.now(ZoneInfo(agent_timezone()))
        return {
            "timezone": agent_timezone(),
            "isoDateTime": now.isoformat(),
            "date": now.date().isoformat(),
            "time": now.strftime("%H:%M:%S"),
            "weekday": JAPANESE_WEEKDAYS[now.weekday()],
            "formatted": f"今日は{now.year}年{now.month}月{now.day}日（{JAPANESE_WEEKDAYS[now.weekday()]}）です。現在時刻は{now.strftime('%H:%M')}です。",
        }

    return [get_current_datetime]
