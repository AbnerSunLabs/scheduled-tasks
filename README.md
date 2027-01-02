# scheduled-tasks

GitHub Actions 定时任务：将 **红色火箭（`hongsehuojian`）** ETF 日 K 与指数估值同步到 Supabase PostgreSQL；并维护共享行情表的 **RLS**（`cockpit_apply_*` 函数仍由历史 migration 提供）。

> 说明：ETF **价格**、补缺、指数估值与行业权重主源均为红色火箭（不再使用 Yahoo Finance / yfinance、BaoStock、AKShare）。汇率同步与 `fx_rates` 表已下线。驾驶舱用户账本 12 表已下线。`etf_daily` 不维护成交额；**无交易日历表**。定时闹钟在数据库里，到点叫醒对应的 GitHub 任务并写上上海日期；带日期的任务才用公开 HTTP 判断这一天是否为交易日（休市跳过；查询失败则继续运行并记录日志），见 [doc/ashare-trading-day-gate.md](./doc/ashare-trading-day-gate.md)。

本仓库独立于 `stock-view` / `stock-charts`。旧指数日线表 `index_daily_prices` 已删除；`index_daily_metrics` 存收盘/PE/PB（Phase 1 主跑沪深 300）。红色火箭 job `sync_hongsehuojian_fill_validate` 可刷新 `index_valuation` 与 `index_daily_metrics` PE/PB。表结构见 [doc/supabase-schema.md](./doc/supabase-schema.md)。

> 闹钟时点：全部闹钟只用这几个北京时间——工作日 09:40、10:40、16:00、19:15、19:30、20:15、20:30、21:15、21:30、22:30、23:30（其中 22:30 / 23:30 专供场外基金净值晚间披露重试），周日 10:00、11:00。能同时跑的任务放在同一个时点。只许在这些时点上登记闹钟，由 `tests/test_alarm_slots.py` 守着，要加时点先改它；估值和指数收盘不许落在同一档，也由它守着。
>
> 两组晚间的时点不并成一组：指数估值和指数收盘都会写沪深300当天的收盘，后写的覆盖先写的。两个任务错开一刻钟，通常是估值先写、指数收盘后写；并到同一档就一定变成看谁先跑完。

## 当前范围

### ETF 日 K

- 从 `etf_pool` 读取当前池（排除黑名单后断言 19 只）。
- 写入 `etf_daily`：不复权 OHLCV + 前复权 OHLC + `price_source='hongsehuojian'`；已官网纠偏（`sse`/`szse`）的行不覆盖不复权 OHLC。
- 写入 `sync_runs`（`job_name=sync_etf_kline_hongsehuojian`；历史 run 可能仍为 `sync_etf_kline_yfinance`）。
- 模式：`full` / `incremental` / `adj_check`。
- 闹钟：工作日北京 16:00 试写当日日 K，没拿到时 19:15 / 20:15 再试（和指数估值同一组时点），`etf_pool` 全池有效标的当天收盘均已在库里就不再叫；带日期，休市跳过。周日 10:00 / 11:00 做复权巡检，当天全池已经成功跑过就不再叫。

### 指数估值（红色火箭）

- 数据源：华夏基金「红色火箭」站内 `fundex-quote` JSON（**非官方**）。
- 闹钟：工作日北京 19:15 / 20:15 / 21:15。沪深300估值快照已经是当天就不再叫。带日期，休市跳过。不并进 19:30 那一组，原因见开头的「闹钟时点」。
- Phase 1 默认：`510300` / `000300.SH`；`valuation-only`。
- 写入：
  - `index_valuation`：当日 PE + 5y/10y 均值快照
  - `index_daily_metrics`：PE/PB 日序列（`valuation_source='hongsehuojian'`）
- 本地入口：`python -m scheduled_tasks.jobs.sync_hongsehuojian_fill_validate --mode=valuation-only --etf-code=510300 --index-code=000300.SH`

### 红色火箭补缺 / 校验（手动）

- 默认标的：`512170`（医疗 ETF）+ `399989.SZ`（中证医疗）。
- ETF 补缺、行业权重刷新见 [doc/hongsehuojian-fill-validate.md](doc/hongsehuojian-fill-validate.md)。

### 指数收盘

- 中证官网 `index-perf`（14 只）：沪深300 `000300.SH`、中证500 `000905.SH`、中证A500 `000510.SH`、中证1000 `000852.SH`、中证红利 `000922.SH`、中证红利低波动100 `930955.CSI`、中证医疗 `399989.SZ`、全指医药 `000991.SH`、全指消费 `000990.SH`、内地消费 `000942.SH`、中证细分食品饮料 `000815.SH`、中证传媒 `399971.SZ`、全指信息 `000993.SH`、证券公司 `399975.SZ`。
- 红色火箭日 K（4 只）：恒生指数 `HSI.HI`、恒生医疗 `HSHCI.HI`（港股 16:00 前不写当天），创业板指 `399006.SZ`、创业板R `399606.SZ`（上海 15:00 前不写当天）。
- 新浪离岸日线 `fx_susdcnh`（1 只）：美元兑人民币 `USDCNH.OTH`，收盘按 1 美元计。`indices.code` 用已有的 `OTH` 后缀。
- 只写 `index_daily_metrics.close` 与 `price_source`（`csindex` / `hongsehuojian` / `sina`）；PE/PB 传空，不覆盖红色火箭已有估值。
- 入口：`python -m scheduled_tasks.jobs.sync_index_levels`。
- 闹钟在数据库里：工作日北京时间 19:30、20:30、21:30 叫醒 `Sync index levels`，并写上当天日期与 `is_last_slot`。14 只中证 A 股同源收盘、2 只红色火箭 A 股同源收盘及 3 只非 A 股当日完成记录全部齐全才不再叫。定时重跑会跳过当天已有同源收盘的指数以及同日定时运行已成功的非 A 股指数，只补缺项；手点运行不填日期时全量刷新。

### 指数前十大持仓

- 中证官网 `weight/top10new` 14 只：中证500 `000905.SH`、中证红利 `000922.SH`、中证医疗 `399989.SZ`、全指医药 `000991.SH`、全指消费 `000990.SH`、内地消费 `000942.SH`、中证细分食品饮料 `000815.SH`、中证传媒 `399971.SZ`、全指信息 `000993.SH`、证券公司 `399975.SZ`、中证红利低波动100 `930955.CSI`、沪深300 `000300.SH`、中证1000 `000852.SH`、中证A500 `000510.SH`。
- 国证官网 `sample-detail/detail` 1 只：创业板R `399606.SZ`。官网的成分明细不回显指数，创业板指和它成分相同、两次请求的回包一模一样，所以国证这边只留这一只。
- 每只指数每个数据日十行写进 `index_top_holdings`，数据日用官网给出的那一天。官网只给最新一期，所以每个交易日都要当天拿到；过了次日早上还没拿到的，事后补不回来。
- 名单在 `src/scheduled_tasks/jobs/sync_index_top_holdings.py` 的 `INDEX_HOLDING_SPECS`，和网站仓库（stock-charts）的持仓名单一致。加一只、减一只时要改三处：这里的名单、网站仓库的名单、闹钟迁移 `20261207_dispatch_index_top_holdings_from_db.sql` 里判断「到齐了」用的名单和只数，改完在线上库重新执行那份迁移（有测试核对任务名单和闹钟名单一致）。恒生官网不给权重，不在名单里。
- 写入前复核：正好十条、名次 1 到 10 各一条且权重从大到小、权重都大于 0 且不超过 100%、合计不超过 100%（留舍入误差），通过了才整批替换这只指数这个数据日的十行；库里这一期和要写的逐行相同就不动它。单只失败只回滚这一只。
- 入口：`python -m scheduled_tasks.jobs.sync_index_top_holdings`。不带 `SESSION_DATE`（手点运行）时，官网最新的一期写进去就算完成。
- 闹钟在数据库里：每个工作日北京时间 09:40、10:40 拿前一个交易日定稿（由闹钟把前一工作日写进日期，休市由闸门跳过）；15 只这一天的十行都到齐就不再叫（晚间官网数据常未披露齐，已取消晚间档）。

### 场外基金单位净值

- 当前同步 `004752`（广发中证传媒ETF联接A）、`502010`（易方达中证全指证券公司指数(LOF)A）、`022424`（广发中证A500ETF联接A）和 `162412`（华宝医疗ETF联接A）。
- 数据源：天天基金 `pingzhongdata/{code}.js` 的 `Data_netWorthTrend`。每次把脚本里的全部单位净值 upsert 到 `fund_nav_daily`。
- 入口：`python -m scheduled_tasks.jobs.sync_fund_nav`。
- 闹钟：工作日北京 21:30 / 22:30 / 23:30。名单里每只当天净值都已经在库里就不再叫。带日期，休市跳过。任一当天净值还没披露时任务失败，下一档再试；下一交易日的成功跑会把漏掉的日期一并补上。

### 官网双源校验（手动）

- 上交所（ETF）+ 中证（指数）vs 库；默认只比对告警，`--apply-official --yes` 才纠偏；纠偏后主写不覆盖不复权 OHLC，`adj_check` 仍可刷复权列。
- 定时闹钟已下线（ETF 主源已切换为红色火箭），保留手动按需触发。
- 入口：`python -m scheduled_tasks.jobs.sync_official_cross_check`（见 [doc/official-cross-check.md](doc/official-cross-check.md)）

### 西安楼市数据同步

- 同步 4 个官方数据源至 Supabase 只读表（`anon` 与 `authenticated` 均只读）：国家统计局 70 城二手住宅价格指数（`real_estate_nbs_70city`）、西安住建局二手住宅网签月报（`real_estate_xian_zjj_monthly`）、中国货币网 LPR 月度报价（`real_estate_lpr_monthly`）、西安市公共资源交易中心住宅用地成交（`real_estate_xian_land_deals`）；另维护仅 `authenticated` 可读的重点小区成交表（`real_estate_community_deals`）与小区租赁表（`real_estate_community_rentals`）。
- 入口：`python -m scheduled_tasks.jobs.sync_xian_real_estate --mode incremental|full [--seed-community]`。
- 闹钟：周日北京 10:00 / 11:00（与 ETF 复权巡检同槽位，无写冲突，不挂 A 股交易日闸门），当天已存在成功记录时跳过 11:00 重试档。

### 共享 RLS（历史 cockpit migration）

- 函数与共享表 policy：`src/scheduled_tasks/models/migrations/20260710_cockpit_ledger_and_fx_rates.sql`（历史文件名保留；曾建账本 12 表与 `fx_rates`）
- 下线账本 12 表：`20260820_drop_cockpit_ledger.sql`（跑完 20260710 后必须再跑，避免空表被重建）
- 下线汇率：`20260721_drop_fx_rates.sql`

全部 7 个工作流（ETF 日 K、指数估值、指数收盘、指数前十大持仓、场外基金净值、官网双源校验、西安楼市）在主任务失败或部分失败时均通过 **Bark** 推送（`BARK_KEY`），附带失败标的/数据源摘要与本次 GitHub Actions 运行链接。其中 6 个多档重试的定时工作流接入了显式末档告警闸门（`src/scheduled_tasks/alert_gate.py` + 迁移 `20261229_alert_gate_and_index_dispatch.sql`，与 `tests/test_alarm_slots.py` 自动对账）：数据库闹钟派发时显式写入 `is_last_slot`（手点默认 `true`），仅在最后一档仍未补齐、发生任务级异常崩溃（无摘要、`fatal=true`、含 `traceback` 或无有效标的代码）、或手动触发失败时推送，中间重试档静默等待自动补跑。无邮箱通知 step。

> 说明：`sync_runs.index_codes` 为历史命名遗留，语义为「本 run 涉及的标的代码」。

## Required GitHub Configuration

Repository Secrets:

- `DATABASE_URL`：Supabase PostgreSQL 连接串
- `BARK_KEY`：Bark 推送 key（未配置时跳过通知，不阻断主任务）

Do not print secret values in logs, documents, issue comments, or chat.

## Supabase Setup

1. 新建库：在 SQL Editor 执行 `src/scheduled_tasks/models/schema.sql`。
2. 已有库（含旧 `etf_grid_*` 表名）：执行幂等迁移

```bash
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260709_etf_rename_and_adj_columns.sql
```

3. 共享 RLS（**已有库必跑**；20260710 仍会建账本表，紧接着 drop）：

```bash
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260710_cockpit_ledger_and_fx_rates.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260820_drop_cockpit_ledger.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_etf_pool_authenticated_read.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_index_market_anon_read.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260721_add_index_daily_metrics.sql
```

4. **下线汇率表**（须单独授权）：

```bash
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260721_drop_fx_rates.sql
```

5. **ETF 池表更名** / **指数估值表更名**：见下方历史步骤。

```bash
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260715_rename_etf_pool_snapshots_to_etf_pool.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260719_rename_etf_valuation_to_index_valuation.sql
```

6. **补齐 159915、入池 563360 并回填历史行情**：

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20260928_add_etfs_159915_563360.sql
python3 -m scheduled_tasks.jobs.sync_etf_kline_hongsehuojian \
  --mode=full --codes=159915,563360
```

7. **指数前十大持仓**（先建表并回填，再启用闹钟）：

```bash
# 建表、行级安全和只读授权在同一个事务里（幂等）。网站上线前必须先跑这一份。
# 单独执行，不要再套 --single-transaction。
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261207_index_top_holdings.sql &&
# 回填前先确认 indices 里这 15 只父记录都在。基线不播种指数行；
# 收盘任务 sync_index_levels 拉到数据后才会补上。创业板R 399606.SZ 只在收盘名单里，
# 回填前要先成功跑过一次指数收盘同步，否则外键会整只回滚。
# 回填放在启用闹钟之前，避免和自动任务同时写同一期。
# 退出码不是 0 就停在这里，整块粘贴也不会继续登记闹钟。
python3 -m scheduled_tasks.jobs.sync_index_top_holdings &&
# 闹钟。要等 sync-index-top-holdings.yml 合并进 main 之后再跑：闹钟叫的是主干上的工作流。
# 还要先跑过 20261108 的两份闹钟迁移（private schema、github_workflow_dispatch），见 doc/supabase-schema.md。
# 取消旧档和重新登记在同一个事务里。单独执行，不要再套 --single-transaction。
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261207_dispatch_index_top_holdings_from_db.sql
```

8. **把闹钟统一到一组时点**（已经按旧时点登记过闹钟的库执行一次）：

```bash
# 只改登记的时间，各个任务「今天做过了就不再叫」的判断不动。
# 取消旧档和重新登记在同一个事务里，可重跑。单独执行，不要再套 --single-transaction。
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261208_unify_alarm_slots.sql
```

9. **启用末档 Bark 告警标记与指数收盘全口径判停**（更新 7 个 `private.dispatch_*` 函数，不改已登记的闹钟时点；需在工作流合入 `main` 后执行，幂等可重跑）：

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261229_alert_gate_and_index_dispatch.sql
```

10. **指数收盘迁出东方财富与下线标普 500**（上线顺序：先合并推送新版代码 → 确认 GitHub Actions 无在途旧版 `sync-index-levels` / `sync-etf-kline` / `sync-index-valuation` 运行，且勿重跑切换前的历史 workflow run → 依次执行下方两份幂等迁移 → 只读核对 `etf_pool` 为 19 只且 `513500` / `SPX.OTH` 均为 0 行）：

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261230_switch_index_levels_off_eastmoney.sql
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261230_drop_spx_513500.sql
```

11. **新增家庭财务房贷计算器方案表**（`public.family_mortgage_plans`，每账号唯一主方案，叠加 owner 与家庭白名单 RLS，幂等可重跑）：

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20261231_family_mortgage_plans.sql
```

## 本地运行

```bash
python3 -m pip install -e ".[dev]"
unset DATABASE_URL   # 如需强制用 .env

# ETF 日 K
python3 -m scheduled_tasks.jobs.sync_etf_kline_hongsehuojian --mode=incremental

# 指数估值（沪深 300）
python3 -m scheduled_tasks.jobs.sync_hongsehuojian_fill_validate \
  --mode=valuation-only --etf-code=510300 --index-code=000300.SH

# 指数前十大持仓（不带日期：写官网最新的一期）
python3 -m scheduled_tasks.jobs.sync_index_top_holdings

# 官网校验
python3 -m scheduled_tasks.jobs.sync_official_cross_check --from-pool
```

## 只读验证

```sql
select trade_date, current_pe_ttm from index_valuation where tracking_index_code = '000300.SH';
select max(trade_date), count(*) filter (where pe_ttm is not null)
from index_daily_metrics where index_code = '000300.SH';
select to_regclass('public.fx_rates');  -- 期望 null

-- 指数前十大持仓：每个数据日应是 15 只 × 10 行
select as_of_date, count(distinct index_code) as indices, count(*) as rows
from index_top_holdings
group by as_of_date
order by as_of_date desc
limit 10;
```
