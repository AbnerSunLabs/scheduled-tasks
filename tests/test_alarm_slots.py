"""全部数据库闹钟的时点对账。

把登记闹钟的迁移脚本按文件名顺序走一遍，得到的最终闹钟必须和名单一致，而且只能落在统一的那几个时点上。
要加一个时点：先想清楚它为什么并不进已有的时点，
再改 ALLOWED_SLOTS、DEPLOYED_ALARMS 和 README 里的时点。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

MIGRATIONS = Path(__file__).parent.parent / "src/scheduled_tasks/models/migrations"

# 统一后的时点：(北京时间, 星期)。库时钟是 UTC、没有夏令时，北京时间比它早 8 小时。
# 1-5 是工作日，0 是周日
ALLOWED_SLOTS = {
    ("09:40", "1-5"),
    ("10:40", "1-5"),
    ("16:00", "1-5"),
    ("19:15", "1-5"),
    ("19:30", "1-5"),
    ("20:15", "1-5"),
    ("20:30", "1-5"),
    ("21:15", "1-5"),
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
    # 19:15 / 20:15 / 21:15：沪深300估值；20:15、21:15 另有官网双源校验
    "dispatch-index-valuation-1915": ("15 11 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-valuation-2015": ("15 12 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-valuation-2115": ("15 13 * * 1-5", "dispatch_index_valuation"),
    "dispatch-official-cross-check-2015": ("15 12 * * 1-5", "dispatch_official_cross_check"),
    "dispatch-official-cross-check-2115": ("15 13 * * 1-5", "dispatch_official_cross_check"),
    # 19:30 / 20:30 / 21:30：指数收盘、前十大持仓；ETF 是 16:00 没拿到时在这里重试
    "dispatch-etf-kline-1930": ("30 11 * * 1-5", "dispatch_etf_kline_evening"),
    "dispatch-etf-kline-2030": ("30 12 * * 1-5", "dispatch_etf_kline_evening"),
    "dispatch-etf-kline-2130": ("30 13 * * 1-5", "dispatch_etf_kline_evening"),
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
    # 周日：复权巡检
    "dispatch-etf-adj-1000": ("0 2 * * 0", "dispatch_etf_adj_check"),
    "dispatch-etf-adj-1100": ("0 3 * * 0", "dispatch_etf_adj_check"),
}

# 这两个任务都写沪深300当天的收盘，后写的覆盖先写的。靠估值早一刻钟先写、指数收盘后写，
# 让官网的收盘最后落库；落到同一档就变成看谁先跑完
WRITERS_OF_THE_SAME_CLOSE = {"dispatch_index_valuation", "dispatch_index_level_sync"}

# 还没在线上登记的那份脚本，和它登记的闹钟：场外基金净值。表没建、任务没跑过，
# 闹钟还停在原来的 21:30 / 22:30 / 23:30，上线时再并进统一的时点。
# 这是欠账：名字、表达式、调用的函数都钉在这里，只许减少，不许再加别的
NOT_DEPLOYED_YET = {
    "20261108_fund_nav_daily.sql": {
        "dispatch-fund-nav-2130": ("30 13 * * 1-5", "dispatch_fund_nav_sync"),
        "dispatch-fund-nav-2230": ("30 14 * * 1-5", "dispatch_fund_nav_sync"),
        "dispatch-fund-nav-2330": ("30 15 * * 1-5", "dispatch_fund_nav_sync"),
    }
}

# 登记闹钟的唯一写法：cron.schedule('名字', 'cron', $$select private.函数()$$)
_SCHEDULE_HEAD = r"cron\.schedule\(\s*'([^']+)',\s*'([^']+)',"
_SCHEDULE_BODY = r"\s*\$\$select private\.(\w+)\(\)\$\$"
SCHEDULE = re.compile(_SCHEDULE_HEAD + _SCHEDULE_BODY)
CANCELLED = re.compile(r"foreach job_name in array array\[(.*?)\]", re.S)
UNSCHEDULE = "perform cron.unschedule(job_name);"


def alarm_events(text: str, source: str) -> list[tuple[int, str, tuple]]:
    """一份脚本里的「取消」和「登记」，按在文件里出现的先后排好。

    认不出的写法直接报错，不悄悄漏掉：换个引号写法登记、或者只留取消名单却不真取消，都在这里被拦住。
    """
    schedules = list(SCHEDULE.finditer(text))
    cancelled = list(CANCELLED.finditer(text))
    if text.count("cron.schedule(") != len(schedules):
        raise AssertionError(f"{source} 里有按认不出的写法登记的闹钟")
    if text.count("cron.unschedule(") != len(cancelled) or text.count(UNSCHEDULE) != len(cancelled):
        raise AssertionError(f"{source} 的取消写法和别处不一样：每个取消名单配一句 {UNSCHEDULE}")

    events: list[tuple[int, str, tuple]] = []
    for match in cancelled:
        # 取消名单后面、下一条登记之前，必须真的有一句取消
        following = text[match.end() :]
        next_schedule = SCHEDULE.search(following)
        stop = next_schedule.start() if next_schedule else len(following)
        if UNSCHEDULE not in following[:stop]:
            raise AssertionError(f"{source} 的取消名单后面没有 {UNSCHEDULE}")
        events.append((match.start(), "cancel", tuple(re.findall(r"'([^']+)'", match.group(1)))))
    for match in schedules:
        events.append((match.start(), "schedule", match.groups()))
    return sorted(events, key=lambda event: event[0])


def apply_events(alarms: dict[str, tuple[str, str]], text: str, source: str) -> None:
    for _position, kind, payload in alarm_events(text, source):
        if kind == "cancel":
            for name in payload:
                alarms.pop(name, None)
        else:
            name, cron, function = payload
            alarms[name] = (cron, function)


def final_alarms(skip: frozenset[str] = frozenset()) -> dict[str, tuple[str, str]]:
    """按文件名顺序执行各份脚本里的「取消」和「登记」，留下最后的闹钟。"""
    alarms: dict[str, tuple[str, str]] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name not in skip:
            apply_events(alarms, path.read_text(encoding="utf-8"), path.name)
    return alarms


def registered_by(filename: str) -> dict[str, tuple[str, str]]:
    """只走一份脚本时它登记下的闹钟。"""
    return final_alarms(frozenset(path.name for path in MIGRATIONS.glob("*.sql")) - {filename})


def shanghai_slot(cron: str) -> tuple[str, str]:
    minute, hour, _day, _month, weekday = cron.split()
    return f"{(int(hour) + 8) % 24:02d}:{int(minute):02d}", weekday


def deployed_alarms() -> dict[str, tuple[str, str]]:
    """各份脚本走完后线上会有的闹钟。"""
    return final_alarms(frozenset(NOT_DEPLOYED_YET))


def test_deployed_alarms_are_exactly_the_agreed_list() -> None:
    assert deployed_alarms() == DEPLOYED_ALARMS


def test_every_alarm_sits_on_an_allowed_slot_and_names_it() -> None:
    # 既看名单，也看脚本走出来的结果：脚本里真多出一个时点外的闹钟，这里直接报
    for name, (cron, _function) in {**deployed_alarms(), **DEPLOYED_ALARMS}.items():
        assert shanghai_slot(cron) in ALLOWED_SLOTS, f"{name} 不在统一的时点上：{cron}"
        # 名字里的时间和实际时间对得上：看名字就知道几点叫
        assert name.endswith("-" + shanghai_slot(cron)[0].replace(":", "")), name


def test_the_two_writers_of_the_same_close_never_share_a_slot() -> None:
    by_slot: dict[str, set[str]] = {}
    for cron, function in {**deployed_alarms(), **DEPLOYED_ALARMS}.values():
        by_slot.setdefault(cron, set()).add(function)
    for cron, functions in by_slot.items():
        assert not WRITERS_OF_THE_SAME_CLOSE <= functions, (
            f"{cron} 这一档估值和指数收盘会互相覆盖收盘"
        )


def test_the_undeployed_script_registers_exactly_its_known_debt() -> None:
    ((filename, debt),) = NOT_DEPLOYED_YET.items()

    # 欠账只许减少：这份脚本里的名字、表达式、函数动了，这里就得跟着改
    assert registered_by(filename) == debt


def test_the_parser_refuses_writings_it_cannot_read() -> None:
    # 换一种等价的引号写法登记闹钟：认不出就报错，不能当成没登记
    tagged = "select cron.schedule('x-0800', '0 0 * * 1-5', $job$select private.f()$job$);"
    with pytest.raises(AssertionError, match="认不出"):
        alarm_events(tagged, "示例")

    # 留着取消名单，却没有真的取消
    hollow = "do $$ begin foreach job_name in array array['x'] loop null; end loop; end $$;"
    with pytest.raises(AssertionError, match="取消"):
        alarm_events(hollow, "示例")

    # 取消名单写在登记之后，中间隔着别的登记：取消那一句必须紧跟在名单后面
    misplaced = (
        "do $$ begin foreach job_name in array array['x'] loop null; end $$;\n"
        "select cron.schedule('x-0800', '0 0 * * 1-5', $$select private.f()$$);\n" + UNSCHEDULE
    )
    with pytest.raises(AssertionError, match="后面没有"):
        alarm_events(misplaced, "示例")
