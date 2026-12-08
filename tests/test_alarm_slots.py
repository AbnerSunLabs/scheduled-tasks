"""全部数据库闹钟的时点对账。

把登记闹钟的迁移脚本按文件名顺序走一遍，得到的最终闹钟必须和名单一致，
而且只能落在统一的那几个时点上。要加一个时点：先想清楚它为什么并不进已有的时点，
再改 ALLOWED_SLOTS、DEPLOYED_ALARMS 和 README 里的时点。
"""

from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).parent.parent / "src/scheduled_tasks/models/migrations"

# 统一后的时点：(北京时间, 星期)。库时钟是 UTC、没有夏令时，北京时间比它早 8 小时。
# 1-5 是工作日，0 是周日
ALLOWED_SLOTS = {
    ("09:40", "1-5"),
    ("10:40", "1-5"),
    ("16:00", "1-5"),
    ("19:30", "1-5"),
    ("20:30", "1-5"),
    ("21:30", "1-5"),
    ("10:00", "0"),
    ("11:00", "0"),
}

# 线上应该有的全部闹钟：闹钟名 → (库里的 cron, 调用的函数)
DEPLOYED_ALARMS = {
    # 09:40 / 10:40：补前一交易日
    "dispatch-etf-kline-0940": ("40 1 * * 1-5", "dispatch_etf_kline_morning"),
    "dispatch-etf-kline-1040": ("40 2 * * 1-5", "dispatch_etf_kline_morning"),
    "dispatch-index-top-holdings-0940": (
        "40 1 * * 1-5",
        "dispatch_index_top_holdings_morning",
    ),
    "dispatch-index-top-holdings-1040": (
        "40 2 * * 1-5",
        "dispatch_index_top_holdings_morning",
    ),
    # 16:00：ETF 当日日 K 的第一次
    "dispatch-etf-kline-1600": ("0 8 * * 1-5", "dispatch_etf_kline_evening"),
    # 19:30 / 20:30 / 21:30：当日取数；ETF 是 16:00 没拿到时在这里重试
    "dispatch-etf-kline-1930": ("30 11 * * 1-5", "dispatch_etf_kline_evening"),
    "dispatch-etf-kline-2030": ("30 12 * * 1-5", "dispatch_etf_kline_evening"),
    "dispatch-etf-kline-2130": ("30 13 * * 1-5", "dispatch_etf_kline_evening"),
    "dispatch-index-valuation-1930": ("30 11 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-valuation-2030": ("30 12 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-valuation-2130": ("30 13 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-levels-1930": ("30 11 * * 1-5", "dispatch_index_level_sync"),
    "dispatch-index-levels-2030": ("30 12 * * 1-5", "dispatch_index_level_sync"),
    "dispatch-index-levels-2130": ("30 13 * * 1-5", "dispatch_index_level_sync"),
    "dispatch-index-top-holdings-1930": (
        "30 11 * * 1-5",
        "dispatch_index_top_holdings_evening",
    ),
    "dispatch-index-top-holdings-2030": (
        "30 12 * * 1-5",
        "dispatch_index_top_holdings_evening",
    ),
    "dispatch-index-top-holdings-2130": (
        "30 13 * * 1-5",
        "dispatch_index_top_holdings_evening",
    ),
    # 20:30 / 21:30：官网双源校验，比对上一档取数写进库的结果
    "dispatch-official-cross-check-2030": ("30 12 * * 1-5", "dispatch_official_cross_check"),
    "dispatch-official-cross-check-2130": ("30 13 * * 1-5", "dispatch_official_cross_check"),
    # 周日：复权巡检
    "dispatch-etf-adj-1000": ("0 2 * * 0", "dispatch_etf_adj_check"),
    "dispatch-etf-adj-1100": ("0 3 * * 0", "dispatch_etf_adj_check"),
}

# 还没在线上登记的那份脚本，和它登记的闹钟：场外基金净值。表没建、任务没跑过，
# 闹钟还停在原来的 21:30 / 22:30 / 23:30，上线时再并进统一的时点。
# 这是欠账：只许减少，不许再加别的
NOT_DEPLOYED_YET = {
    "20261108_fund_nav_daily.sql": (
        "dispatch-fund-nav-2130",
        "dispatch-fund-nav-2230",
        "dispatch-fund-nav-2330",
    )
}

SCHEDULE = re.compile(
    r"cron\.schedule\(\s*'([^']+)',\s*'([^']+)',\s*\$\$select private\.(\w+)\(\)\$\$"
)
CANCELLED = re.compile(r"foreach job_name in array array\[(.*?)\]", re.S)


def final_alarms(skip: frozenset[str] = frozenset()) -> dict[str, tuple[str, str]]:
    """按文件名顺序执行各份脚本里的「取消」和「登记」，留下最后的闹钟。"""
    alarms: dict[str, tuple[str, str]] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name in skip:
            continue
        text = path.read_text(encoding="utf-8")
        for block in CANCELLED.findall(text):
            for name in re.findall(r"'([^']+)'", block):
                alarms.pop(name, None)
        for name, cron, function in SCHEDULE.findall(text):
            alarms[name] = (cron, function)
    return alarms


def shanghai_slot(cron: str) -> tuple[str, str]:
    minute, hour, _day, _month, weekday = cron.split()
    return f"{(int(hour) + 8) % 24:02d}:{int(minute):02d}", weekday


def test_deployed_alarms_are_exactly_the_agreed_list() -> None:
    assert final_alarms(frozenset(NOT_DEPLOYED_YET)) == DEPLOYED_ALARMS


def test_every_alarm_sits_on_an_allowed_slot_and_names_it() -> None:
    for name, (cron, _function) in DEPLOYED_ALARMS.items():
        assert shanghai_slot(cron) in ALLOWED_SLOTS, f"{name} 不在统一的时点上：{cron}"
        # 名字里的时间和实际时间对得上：看名字就知道几点叫
        assert name.endswith("-" + shanghai_slot(cron)[0].replace(":", "")), name


def test_the_only_alarms_off_the_grid_are_the_ones_not_deployed_yet() -> None:
    pending = {
        name: job for name, job in final_alarms().items() if DEPLOYED_ALARMS.get(name) != job
    }

    # 欠账只许减少：这里多出别的名字，说明又加了不在统一时点上的闹钟
    assert sorted(pending) == sorted(NOT_DEPLOYED_YET["20261108_fund_nav_daily.sql"])
