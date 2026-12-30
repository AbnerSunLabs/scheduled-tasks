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

# 线上应该有的全部闹钟（6 个核心任务 / 18 档）：闹钟名 → (库里的 cron, 调用的函数)
DEPLOYED_ALARMS = {
    # 09:40 / 10:40：指数前十大持仓（补前一交易日官网定稿）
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
    # 19:30 / 20:30 / 21:30：指数收盘
    "dispatch-index-levels-1930": ("30 11 * * 1-5", "dispatch_index_level_sync"),
    "dispatch-index-levels-2030": ("30 12 * * 1-5", "dispatch_index_level_sync"),
    "dispatch-index-levels-2130": ("30 13 * * 1-5", "dispatch_index_level_sync"),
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
    """全部 7 个定时工作流失败时都必须走 Bark 推送，且 6 个多档定时工作流接入显式末档闸门。"""
    workflows_dir = Path(__file__).parent.parent / ".github/workflows"
    workflows = sorted(workflows_dir.glob("sync-*.yml"))
    assert len(workflows) == 7
    scheduled_workflows = {
        "sync-etf-kline.yml",
        "sync-fund-nav.yml",
        "sync-index-levels.yml",
        "sync-index-top-holdings.yml",
        "sync-index-valuation.yml",
        "sync-xian-real-estate.yml",
    }
    for wf in workflows:
        text = wf.read_text(encoding="utf-8")
        assert "notify-bark:" in text, f"{wf.name} 缺少 notify-bark"
        assert "if: failure()" in text, f"{wf.name} 的 notify-bark 未限定 if: failure()"
        assert "BARK_KEY" in text, f"{wf.name} 未读取 BARK_KEY"
        assert "https://api.day.app/push" in text, f"{wf.name} 未调用 Bark 推送接口"
        if wf.name in scheduled_workflows:
            assert "is_last_slot:" in text, f"{wf.name} 缺少 is_last_slot 输入声明"
            assert "scheduled_tasks.alert_gate" in text, f"{wf.name} 未接入末档告警闸门"
            assert '--is-last-slot "${IS_LAST_SLOT:-true}"' in text, (
                f"{wf.name} 未向 alert_gate 传入 IS_LAST_SLOT（默认 true）"
            )
            assert "outputs.should_notify != 'false'" in text, (
                f"{wf.name} 的 notify-bark 未按 should_notify != 'false' 过滤中间档"
            )


def test_db_dispatch_migration_last_slot_cutoffs_match_deployed_alarms() -> None:
    """按迁移顺序合并后的现役派发函数，is_last_slot 阈值须与最晚档减 5 分钟一致。"""
    by_function: dict[str, list[int]] = {}
    for _name, (cron, function) in DEPLOYED_ALARMS.items():
        by_function.setdefault(function, []).append(shanghai_minutes(cron))

    fn_pattern = re.compile(
        r"create\s+or\s+replace\s+function\s+private\.(\w+)\s*\(\)(.*?)\$\$;",
        re.S | re.I,
    )
    bodies: dict[str, str] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        sql = strip_sql_comments(path.read_text(encoding="utf-8"))
        for match in fn_pattern.finditer(sql):
            if match.group(1) in by_function:
                bodies[match.group(1)] = match.group(2)

    assert set(bodies) == set(by_function), (
        f"迁移中的派发函数与 DEPLOYED_ALARMS 不一致：diff={set(bodies) ^ set(by_function)}"
    )

    cutoff_pattern = re.compile(
        r"is_last_slot\s*:=\s*shanghai_now::time\s*>=\s*time\s*'(\d{2}):(\d{2})'"
    )
    for function, slot_minutes in by_function.items():
        body = bodies[function]
        assert "'is_last_slot'" in body, f"{function} 未向 workflow_dispatch 传入 is_last_slot"
        match = cutoff_pattern.search(body)
        assert match is not None, f"{function} 缺少末档时刻阈值判断"
        cutoff_minutes = int(match.group(1)) * 60 + int(match.group(2))
        expected_cutoff = max(slot_minutes) - 5
        assert cutoff_minutes == expected_cutoff, (
            f"{function} 末档阈值漂移：SQL={clock(cutoff_minutes)} "
            f"期望={clock(expected_cutoff)}（最晚档 {clock(max(slot_minutes))} 减 5 分钟）"
        )
