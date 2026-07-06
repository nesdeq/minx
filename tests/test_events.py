"""Stall watchdog: notices fire between lines, never inside one."""

import time

from minx.core import events
from minx.settings import Settings


def test_stall_notice_prints_when_no_line_is_open(capsys):
    ctx = events.StreamContext(Settings())
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert "·" in capsys.readouterr().out


def test_stall_notice_suppressed_while_text_is_open(capsys):
    ctx = events.StreamContext(Settings())
    ctx.text_open = True
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert capsys.readouterr().out == ""


def test_stall_notice_suppressed_while_dim_is_open(capsys):
    ctx = events.StreamContext(Settings())
    ctx.dim_open = True
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert capsys.readouterr().out == ""
