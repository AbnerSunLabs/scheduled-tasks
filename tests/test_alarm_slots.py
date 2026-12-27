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
    # 场外基金单位净值晚间披露较晚（常到 22:00 后出齐），21:30 起顺延两档重试
    ("22:30", "1-5"),
    ("23:30", "1-5"),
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
    # 19:15 / 20:15 / 21:15：沪深300估值；19:15、20:15 另有 ETF 当日日 K 的重试
    "dispatch-index-valuation-1915": ("15 11 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-valuation-2015": ("15 12 * * 1-5", "dispatch_index_valuation"),
    "dispatch-index-valuation-2115": ("15 13 * * 1-5", "dispatch_index_valuation"),
    "dispatch-etf-kline-1915": ("15 11 * * 1-5", "dispatch_etf_kline_evening"),
    "dispatch-etf-kline-2015": ("15 12 * * 1-5", "dispatch_etf_kline_evening"),
    # 19:30 / 20:30 / 21:30：指数收盘、前十大持仓；20:30、21:30 另有官网双源校验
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
    "dispatch-official-cross-check-2030": ("30 12 * * 1-5", "dispatch_official_cross_check"),
    "dispatch-official-cross-check-2130": ("30 13 * * 1-5", "dispatch_official_cross_check"),
    # 21:30 / 22:30 / 23:30：场外基金单位净值（4 只联接基金当晚披露较晚）
    "dispatch-fund-nav-2130": ("30 13 * * 1-5", "dispatch_fund_nav_sync"),
    "dispatch-fund-nav-2230": ("30 14 * * 1-5", "dispatch_fund_nav_sync"),
    "dispatch-fund-nav-2330": ("30 15 * * 1-5", "dispatch_fund_nav_sync"),
    # 周日：复权巡检与西安楼市数据同步
    "dispatch-etf-adj-1000": ("0 2 * * 0", "dispatch_etf_adj_check"),
    "dispatch-etf-adj-1100": ("0 3 * * 0", "dispatch_etf_adj_check"),
    "dispatch-xian-real-estate-1000": ("0 2 * * 0", "dispatch_xian_real_estate"),
    "dispatch-xian-real-estate-1100": ("0 3 * * 0", "dispatch_xian_real_estate"),
}

# 这两个任务都写沪深300当天的收盘，后写的覆盖先写的。两个任务错开一刻钟，
# 通常是估值先写、指数收盘后写；落到同一档就一定变成看谁先跑完
WRITERS_OF_THE_SAME_CLOSE = {"dispatch_index_valuation", "dispatch_index_level_sync"}

# 官网双源校验遇到「库里缺当天的行」只计数、照样算成功。所以 ETF 当日日 K 的每一次尝试之后，
# 当晚都必须再有一次校验（至少隔一刻钟）；否则后写进来的日线当天没人比对，校验还报了成功
ETF_DAILY_WRITERS = {"dispatch_etf_kline_evening"}
FOLLOWS_ETF_DAILY = "dispatch_official_cross_check"

# 尚未在线上登记的欠账脚本（现已清零，不允许新增未上线欠账）
NOT_DEPLOYED_YET: dict[str, dict[str, tuple[str, str]]] = {}

# 登记闹钟的唯一写法：cron.schedule('名字', 'cron', $$select private.函数()$$)。
# 候选放宽到「函数名和括号之间有空白」「schedule_in_database」「不分大小写」：
# 这些写法在库里同样会生效，认不出时必须报错，不能当成没登记
_SCHEDULE_CALL = re.compile(r"cron\.schedule(?:_in_database)?\s*\(", re.I)
_SCHEDULED = re.compile(
    r"cron\.schedule\(\s*'([^']+)',\s*'([^']+)',\s*\$\$select private\.(\w+)\(\)\$\$", re.I
)
_CANCELLED = re.compile(r"foreach\s+job_name\s+in\s+array\s+array\[(.*?)\]", re.S | re.I)
# 取消的唯一写法。留着名单却不真取消，在库里等于没取消
UNSCHEDULE_STATEMENT = "perform cron.unschedule(job_name);"
_UNSCHEDULE_CALL = re.compile(r"cron\.unschedule\s*\(", re.I)
_UNSCHEDULED = re.compile(r"perform\s+cron\.unschedule\s*\(\s*job_name\s*\)\s*;", re.I)


def strip_sql_comments(text: str) -> str:
    """去掉 `--` 行注释和块注释。注释里写的登记和取消不算数。单引号字符串里的不算注释。"""
    out: list[str] = []
    quoted = False
    block = False
    line = False
    index = 0
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if line:
            if char == "\n":
                line = False
                out.append(char)
            index += 1
        elif block:
            if char == "*" and nxt == "/":
                block = False
                index += 2
            else:
                index += 1
        elif quoted:
            out.append(char)
            if char == "'":
                if nxt == "'":
                    out.append(nxt)
                    index += 2
                    continue
                quoted = False
            index += 1
        elif char == "'":
            quoted = True
            out.append(char)
            index += 1
        elif char == "-" and nxt == "-":
            line = True
            out.append(" ")
            index += 2
        elif char == "/" and nxt == "*":
            block = True
            out.append(" ")
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


def alarm_events(text: str, source: str) -> list[tuple[int, str, tuple]]:
    """一份脚本里的「取消」和「登记」，按在文件里出现的先后排好。

    认不出的写法直接报错，不悄悄漏掉：换个写法登记、留着取消名单却不真取消，都在这里被拦住。
    """
    code = strip_sql_comments(text)
    schedules = list(_SCHEDULED.finditer(code))
    cancelled = list(_CANCELLED.finditer(code))
    if len(list(_SCHEDULE_CALL.finditer(code))) != len(schedules):
        raise AssertionError(f"{source} 里有按认不出的写法登记的闹钟")
    unschedule_calls = len(list(_UNSCHEDULE_CALL.finditer(code)))
    unscheduled = list(_UNSCHEDULED.finditer(code))
    if unschedule_calls != len(cancelled) or len(unscheduled) != len(cancelled):
        raise AssertionError(
            f"{source} 的取消写法和别处不一样：每个取消名单配一句 {UNSCHEDULE_STATEMENT}"
        )

    events: list[tuple[int, str, tuple]] = []
    for match in cancelled:
        # 取消名单后面、下一条登记之前，必须真的有一句取消
        following = code[match.end() :]
        next_schedule = _SCHEDULED.search(following)
        stop = next_schedule.start() if next_schedule else len(following)
        if not _UNSCHEDULED.search(following[:stop]):
            raise AssertionError(f"{source} 的取消名单后面没有 {UNSCHEDULE_STATEMENT}")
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


def shanghai_minutes(cron: str) -> int:
    minute, hour, _day, _month, _weekday = cron.split()
    return ((int(hour) + 8) % 24) * 60 + int(minute)


def clock(total_minutes: int) -> str:
    """北京时间，只给人看。"""
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def shanghai_slot(cron: str) -> tuple[str, str]:
    minute, hour, _day, _month, weekday = cron.split()
    return f"{(int(hour) + 8) % 24:02d}:{int(minute):02d}", weekday


def deployed_alarms() -> dict[str, tuple[str, str]]:
    """各份脚本走完后线上会有的闹钟。"""
    return final_alarms(frozenset(NOT_DEPLOYED_YET))


def test_deployed_alarms_are_exactly_the_agreed_list() -> None:
    assert deployed_alarms() == DEPLOYED_ALARMS


def test_every_alarm_sits_on_an_allowed_slot_and_names_it() -> None:
    # 名单和脚本走出来的结果各查各的：脚本里真多出一个时点外的闹钟、或者只改了脚本没改名单，都直接报
    for alarms in (deployed_alarms(), DEPLOYED_ALARMS):
        for name, (cron, _function) in alarms.items():
            assert shanghai_slot(cron) in ALLOWED_SLOTS, f"{name} 不在统一的时点上：{cron}"
            # 名字里的时间和实际时间对得上：看名字就知道几点叫
            assert name.endswith("-" + shanghai_slot(cron)[0].replace(":", "")), name


def test_the_two_writers_of_the_same_close_never_share_a_slot() -> None:
    for alarms in (deployed_alarms(), DEPLOYED_ALARMS):
        by_slot: dict[str, set[str]] = {}
        for cron, function in alarms.values():
            by_slot.setdefault(cron, set()).add(function)
        for cron, functions in by_slot.items():
            assert not WRITERS_OF_THE_SAME_CLOSE <= functions, (
                f"{cron} 这一档估值和指数收盘会互相覆盖收盘"
            )


def test_etf_daily_attempts_and_cross_checks_keep_a_quarter_apart() -> None:
    for alarms in (deployed_alarms(), DEPLOYED_ALARMS):
        checks = sorted(
            shanghai_minutes(cron)
            for _name, (cron, function) in alarms.items()
            if function == FOLLOWS_ETF_DAILY
        )
        attempts = sorted(
            shanghai_minutes(cron)
            for _name, (cron, function) in alarms.items()
            if function in ETF_DAILY_WRITERS
        )
        assert checks, "没有官网双源校验的闹钟"
        assert attempts, "没有 ETF 当日日 K 的闹钟"
        for attempt in attempts:
            # 每一次尝试之后当晚还得有一次校验，而且至少隔一刻钟
            assert any(check >= attempt + 15 for check in checks), (
                f"{clock(attempt)} 的 ETF 尝试之后就不再有官网双源校验，"
                "这一次写进来的日线当天没人比对"
            )
        for check in checks:
            # 校验离它前面最近的一次尝试至少一刻钟。挨得太近它会抢在写入之前，库里缺行也照样算成功，
            # 而「当天成功过就不再叫」会让后面的校验也不跑了
            before = [attempt for attempt in attempts if attempt <= check]
            assert not before or check - max(before) >= 15, (
                f"{clock(check)} 的官网双源校验离 {clock(max(before))} 的 ETF 尝试不到一刻钟，"
                "可能抢在写入之前就报了成功"
            )


def test_the_undeployed_script_registers_exactly_its_known_debt() -> None:
    assert NOT_DEPLOYED_YET == {}


def test_the_parser_refuses_writings_it_cannot_read() -> None:
    # 换一种等价的引号写法登记闹钟：认不出就报错，不能当成没登记
    tagged = "select cron.schedule('x-0800', '0 0 * * 1-5', $job$select private.f()$job$);"
    with pytest.raises(AssertionError, match="认不出"):
        alarm_events(tagged, "示例")

    # 函数名和括号之间多一个空格：库里同样生效，也要认出来并报错
    spaced = "select cron.schedule ('x-0800', '0 0 * * 1-5', $$select private.f()$$);"
    with pytest.raises(AssertionError, match="认不出"):
        alarm_events(spaced, "示例")

    # 换一个也能登记闹钟的函数
    in_database = (
        "select cron.schedule_in_database('x-0800', '0 0 * * 1-5', 'select 1', 'db', 'u');"
    )
    with pytest.raises(AssertionError, match="认不出"):
        alarm_events(in_database, "示例")

    # 留着取消名单，却没有真的取消
    hollow = "do $$ begin foreach job_name in array array['x'] loop null; end loop; end $$;"
    with pytest.raises(AssertionError, match="取消"):
        alarm_events(hollow, "示例")

    # 取消那句只是注释，循环里执行的是空语句
    commented_out = (
        "do $$ begin\n-- perform cron.unschedule(job_name);\n"
        "foreach job_name in array array['x'] loop null; end loop; end $$;"
    )
    with pytest.raises(AssertionError, match="取消"):
        alarm_events(commented_out, "示例")

    # 不走取消名单、直接按编号取消：和别处的写法不一样
    direct = (
        "foreach job_name in array array['x']\n"
        "loop perform cron.unschedule(job_name); end loop;\n"
        "select cron.unschedule(42);"
    )
    with pytest.raises(AssertionError, match="取消"):
        alarm_events(direct, "示例")

    # 取消名单写在登记之后，中间隔着别的登记：取消那一句必须紧跟在名单后面
    misplaced = (
        "do $$ begin foreach job_name in array array['x'] loop null; end $$;\n"
        "select cron.schedule('x-0800', '0 0 * * 1-5', $$select private.f()$$);\n"
        "perform cron.unschedule(job_name);"
    )
    with pytest.raises(AssertionError, match="后面没有"):
        alarm_events(misplaced, "示例")


def test_the_parser_ignores_comments_and_reads_equivalent_spellings() -> None:
    commented_out = (
        "-- select cron.schedule('x-0800', '0 0 * * 1-5', $$select private.f()$$);\n"
        "/* cron.schedule('y-0800', '0 0 * * 1-5', $$select private.g()$$); */\n"
        "select 1; -- perform cron.unschedule(job_name);\n"
    )
    assert alarm_events(commented_out, "示例") == []

    # 字符串里出现的登记写法照样报错：它可能是拼出来再执行的动态 SQL，得让人看一眼
    in_a_string = "select 'cron.schedule(' || 'x';"
    with pytest.raises(AssertionError, match="认不出"):
        alarm_events(in_a_string, "示例")

    # 不分大小写、括号前有空白、名单写法换了大小写：都是会生效的登记和取消，照样认出来
    upper = (
        "DO $$ BEGIN FOREACH job_name IN ARRAY ARRAY['x-0800']\n"
        "LOOP PERFORM cron.UNSCHEDULE (job_name); END LOOP; END $$;\n"
        "SELECT Cron.Schedule('x-0940', '40 1 * * 1-5', $$SELECT private.f()$$);\n"
    )
    events = alarm_events(upper, "示例")

    assert [event[1:] for event in events] == [
        ("cancel", ("x-0800",)),
        ("schedule", ("x-0940", "40 1 * * 1-5", "f")),
    ]


def test_every_sync_workflow_has_failure_bark_notification() -> None:
    """全部 7 个定时工作流失败时都必须走 Bark 推送。"""
    workflows_dir = Path(__file__).parent.parent / ".github/workflows"
    workflows = sorted(workflows_dir.glob("sync-*.yml"))
    assert len(workflows) == 7
    for wf in workflows:
        text = wf.read_text(encoding="utf-8")
        assert "notify-bark:" in text, f"{wf.name} 缺少 notify-bark"
        assert "if: failure()" in text, f"{wf.name} 的 notify-bark 未限定 if: failure()"
        assert "BARK_KEY" in text, f"{wf.name} 未读取 BARK_KEY"
        assert "https://api.day.app/push" in text, f"{wf.name} 未调用 Bark 推送接口"
