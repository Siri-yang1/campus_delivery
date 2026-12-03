"""演示时钟。

真实系统用 datetime('now')，但录屏时不可能真的等 15 分钟、30 分钟。
这里把"当前时间"外置成一个小文件：所有业务动作都从它取时间戳，
点一下按钮就能把时间往前推，于是超时取消、自动改派、自动确认
这些规则在同一段视频里可以被真实触发，而不是嘴上讲。
"""

import json
import os
from datetime import datetime, timedelta

from config import CLOCK_FILE, DEMO_START

FMT = "%Y-%m-%d %H:%M:%S"


def parse(ts: str) -> datetime:
    return datetime.strptime(ts, FMT)


def fmt(dt: datetime) -> str:
    return dt.strftime(FMT)


def now() -> datetime:
    try:
        with open(CLOCK_FILE, encoding="utf-8") as f:
            return parse(json.load(f)["now"])
    except Exception:
        return parse(DEMO_START)


def now_str() -> str:
    return fmt(now())


def set_now(dt: datetime) -> str:
    os.makedirs(os.path.dirname(CLOCK_FILE), exist_ok=True)
    with open(CLOCK_FILE, "w", encoding="utf-8") as f:
        json.dump({"now": fmt(dt)}, f, ensure_ascii=False, indent=2)
    return fmt(dt)


def advance(minutes: int) -> str:
    return set_now(now() + timedelta(minutes=minutes))


def reset() -> str:
    return set_now(parse(DEMO_START))


def shift(ts: str, minutes: int) -> str:
    return fmt(parse(ts) + timedelta(minutes=minutes))
