# Supabase 数据库表结构说明

本文档描述当前 Supabase PostgreSQL 实例中的表、视图及关系。

- **指数相关表 / 视图**：基线 DDL 见 `src/scheduled_tasks/models/schema.sql`。旧表 **`index_daily_prices` 已删除**（`migrations/20260718_drop_index_daily_prices.sql`）。红色火箭 job 可刷新 `index_valuation`（当日/5y/10y PE）、`index_daily_metrics`（PE/PB 日序列）与 `index_industry_weights`。
- **Live 相对本仓库 schema 的增量**（以 Studio / `information_schema` 为准；**本仓库尚未完全收录**）：
  - `indices` 增列：`valuation_status` / `valuation_status_reason` / `valuation_source` / `valuation_checked_at`（远程 migration 名 `index_valuation_status`）。
- **ETF 相关表**：定义见 `schema.sql`；`etf_daily` 价格由 `sync_etf_kline_yfinance` 主写，`etf_pool` 只读；红色火箭可对缺失日 INSERT（`price_source='hongsehuojian'`），不覆盖已有行情行。
- **汇率**：`fx_rates` **已下线**（job 已移除；`migrations/20260721_drop_fx_rates.sql`）。历史 run 可能仍出现 `sync_fx_rates_frankfurter`。
- **驾驶舱用户账本 12 表已下线**（`migrations/20260820_drop_cockpit_ledger.sql`）。历史 DDL 仍在 `20260710_cockpit_ledger_and_fx_rates.sql`（该文件仍提供 `cockpit_apply_*` 与共享行情 RLS）；跑完 20260710 后必须再跑 drop。不删 `family_*` / `insurance_policies` / `grid_strategies`。
- **网格计算器保存表 `grid_strategies`**：DDL + RLS 见 `migrations/20260807_grid_strategies.sql`；保存命名配置与成功结果快照，**不是**已下线的 `grid_plans` 交易执行账本；**业务行由 `stock-charts` UI 写入**，本仓库不写业务数据。

RLS：

- 家庭财务表：`authenticated` 仅能读写 `user_id = auth.uid()` 的行（`cockpit_apply_owner_rls`）。
- `grid_strategies`：`authenticated` 仅能 CRUD `user_id = auth.uid()` 的行；**不走**家庭财务白名单；`public` / `anon` 无表权限。
- 已授权共享只读（`authenticated` SELECT；job 经 `DATABASE_URL` 写入）：`etf_daily`、`etf_pool`、`indices`。
- 指数仪表盘公开读：`20260718_index_market_anon_read.sql` 为 `index_valuation`、`index_industry_weights`、`etf_daily`、`etf_pool`、`indices` 补 `anon` + `authenticated` SELECT policy（幂等）。
- `index_daily_metrics`：`20260721_add_index_daily_metrics.sql` 补 `anon`/`authenticated` SELECT（与 Live policy 同名）；`indices` 上仍保留历史 policy `Allow public read indices`（与 `indices_select_*` 并存，效果均为公开 SELECT）。
- `index_top_holdings`：`20261207_index_top_holdings.sql` 补 `anon`/`authenticated` SELECT，并把 Supabase 默认给它们的其余表权限全部收回；写入只走 `sync_index_top_holdings`。
- `schema.sql` 本身不含完整 RLS；已有库请执行 `20260710_cockpit_ledger_and_fx_rates.sql`，**紧接着** `20260820_drop_cockpit_ledger.sql`，并补跑 `20260718_etf_pool_authenticated_read.sql`、`20260718_index_market_anon_read.sql` 与 `20260721_add_index_daily_metrics.sql`。

> 已有库若仍为 `etf_grid_*` 旧名，请先执行：
> `psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260709_etf_rename_and_adj_columns.sql`

## 概览

| 类型 | 名称                     | 说明                                                 | 本方案状态                                         |
| ---- | ------------------------ | ---------------------------------------------------- | -------------------------------------------------- |
| 表   | `indices`                | 指数元数据（Live 另有估值可用性状态列）              | 红色火箭可 ensure 单行                             |
| 表   | `index_daily_metrics`    | 指数日指标（收盘点位 / PE TTM / PB）                 | 红色火箭写估值；`sync_index_levels` 写跟踪指数收盘 |
| 表   | `index_industry_weights` | 指数行业权重（申万分级）                             | **红色火箭主写**                                   |
| 表   | `index_top_holdings`     | 指数前十大持仓（每只指数每个数据日十行，当前 15 只） | **主写** `sync_index_top_holdings`                 |
| 表   | `sync_runs`              | 同步任务执行记录（含 `meta`）                        | **写入**                                           |
| 表   | `etf_pool`               | ETF 当前池（PK=`etf_code`，非历史快照）              | **只读**                                           |
| 表   | `etf_daily`              | ETF 日行情（OHLC + volume + 前/后复权 + 来源）       | **主写**                                           |
| 表   | `fund_nav_daily`         | 场外基金单位净值（当前 004752、502010、022424、162412） | **主写** `sync_fund_nav`                           |
| 表   | `index_valuation`        | 跟踪指数估值快照（当日/5y/10y PE）                   | **红色火箭可写**                                   |
| 视图 | `index_latest_snapshot`  | 指数最新快照（价列仍恒 null + `index_valuation` PE） | 可读                                               |
| 视图 | `index_detail_snapshot`  | 指数各维度最新日期（`latest_price_date` 仍恒 null）  | 可读                                               |

驾驶舱账本 12 表（`portfolio_settings` 等）**已删除**，见 `20260820_drop_cockpit_ledger.sql`。

### 网格计算器保存表（DDL only）

`grid_strategies`：用户命名的网格配置（`config` JSONB）与当次成功结果快照（`result_snapshot` JSONB）；同用户名称按 `lower(btrim(name))` 唯一；本期 `schema_version` 仅允许 `1`。详见 `migrations/20260807_grid_strategies.sql` 与 `stock-charts` 侧 design spec。

## 数据现状

> **2026-09-28 增量验收**：已应用 `20260928_add_etfs_159915_563360.sql`，池规模为 **20**；
> `159915` 共 3,607 行（2011-09-20 → 2026-09-24），`563360` 共 478 行（2024-10-15 → 2026-09-28），
> 两者 `close_qfq` / `close_hfq` 均无缺失。`563360` 首次全量数据由红色火箭补缺写入。
>
> 以下全库统计日期仍为 **2026-07-31**（只读查询 live Supabase），作为历史完整快照保留。

### 表行数总览

| 表                       | 行数       | 备注                                                                                        |
| ------------------------ | ---------- | ------------------------------------------------------------------------------------------- |
| `etf_pool`               | **19**     | 2026-07-31 当日池 19 只；全部有 `tracking_index_code`                                       |
| `etf_daily`              | **43 626** | 覆盖池内 19 码；日期 **2011-09-20 → 2026-07-31**                                            |
| `indices`                | **19**     | 与池跟踪指数一一对应                                                                        |
| `index_valuation`        | **14**     | 最新估值日为 **2026-07-30**；部分跨境/主题指数无可靠估值                                    |
| `index_industry_weights` | **1 003**  | **11** 个指数有权重；as_of 最新 **2026-04-30**                                              |
| `index_daily_metrics`    | **5 960**  | **仅** `000300.SH`；日期 **2002-01-04 → 2026-07-30**                                        |
| `sync_runs`              | **227**    | 含历史 `sync_indices` / `sync_etf_kline_baostock` / `sync_fx_rates_frankfurter` 等旧 job 名 |

> `fx_rates` 与驾驶舱账本 12 表已下线（Live 上 `to_regclass` 应为 null）。

### `etf_daily.price_source` 分布

| price_source    | 行数   | 日期范围                |
| --------------- | ------ | ----------------------- |
| `yfinance`      | 37 793 | 2011-09-20 → 2026-07-30 |
| `hongsehuojian` | 5 821  | 2015-02-05 → 2026-07-31 |
| `adj_gap_fill`  | 12     | 仅 2025-10-24           |

池内 19 只 ETF 的 `close_qfq` / `close_hfq` **均无缺失**。18 只原池 ETF 最新交易日为 **2026-07-30**；新补的 `513970` 为 **2026-07-31**。

### 2026-07-31 `etf_pool` 快照（19）

| etf_code | 名称                           | 分类 | tracking_index_code | aum_yi | snapshot_date |
| -------- | ------------------------------ | ---- | ------------------- | ------ | ------------- |
| 159307   | 博时中证红利低波 100ETF        | 策略 | 930955.CSI          | —      | 2026-07-18    |
| 159915   | 创业板 ETF                     | 宽基 | 399006.SZ           | 642    | 2026-05-22    |
| 159920   | 华夏恒生 ETF                   | 跨境 | HSI.HI              | 421    | 2026-07-16    |
| 159928   | 汇添富中证主要消费 ETF         | 行业 | 000932.SH           | 178    | 2026-07-16    |
| 159938   | 医药卫生 ETF                   | 行业 | 000991.SH           | 128    | 2026-05-22    |
| 159939   | 广发中证全指信息技术 ETF       | 行业 | 000993.SH           | —      | 2026-07-18    |
| 510300   | 沪深 300ETF                    | 宽基 | 000300.SH           | 3985   | 2026-05-22    |
| 510500   | 中证 500ETF                    | 宽基 | 000905.SH           | 512    | 2026-05-22    |
| 512170   | 华宝中证医疗 ETF               | 行业 | 399989.SZ           | 112    | 2026-07-17    |
| 512880   | 证券 ETF                       | 行业 | 399975.SZ           | 260    | 2026-05-22    |
| 512980   | 传媒 ETF                       | 行业 | 399971.SZ           | 68     | 2026-05-22    |
| 513050   | 易方达中证海外中国互联网 50ETF | 跨境 | H30533.CSI          | 205    | 2026-07-16    |
| 513100   | 国泰纳斯达克 100ETF            | 跨境 | NDX.NASDAQ          | 312    | 2026-07-16    |
| 513180   | 华夏恒生科技 ETF               | 跨境 | HSTECH.HI           | 150    | 2026-07-16    |
| 513500   | 博时标普 500ETF                | 跨境 | SPX.OTH             | 180    | 2026-07-16    |
| 513970   | 景顺长城恒生消费 ETF（QDII）   | 跨境 | HSCGSI.HI           | —      | 2026-07-31    |
| 515170   | 食品饮料 ETF                   | 行业 | 000815.SH           | 120    | 2026-05-22    |
| 562500   | 华夏中证机器人 ETF             | 行业 | H30590.CSI          | 55     | 2026-07-16    |
| 588000   | 科创 50ETF                     | 宽基 | 000688.SH           | 918    | 2026-05-22    |

### 指数覆盖矩阵

| 指数 code                                                                                                  | `index_valuation` | `index_industry_weights` | `index_daily_metrics` |
| ---------------------------------------------------------------------------------------------------------- | ----------------- | ------------------------ | --------------------- |
| 000300.SH                                                                                                  | ✓                 | ✓                        | ✓（全库仅此码）       |
| 000688.SH / 000905.SH / 399006.SZ / 000991.SH / 000993.SH / 399971.SZ / 399975.SZ / 399989.SZ / 930955.CSI | ✓                 | ✓                        | —                     |
| 000932.SH                                                                                                  | ✓                 | —                        | —                     |
| HSI.HI / HSTECH.HI                                                                                         | ✓                 | —                        | —                     |
| H30533.CSI / H30590.CSI / HSCGSI.HI / NDX.NASDAQ / SPX.OTH                                                 | —                 | —                        | —                     |

- `indices.valuation_status`：当前 **19 行均为 `unknown`**（`valuation_source` / `valuation_checked_at` 为空）。
- `index_daily_metrics` 来源：`price_source='hongsehuojian'`；其中 3 023 行同时有 `valuation_source='hongsehuojian'`，其余 2 937 行仅有收盘点位。
- 视图 `index_latest_snapshot` / `index_detail_snapshot` **尚未改挂** `index_daily_metrics`：收盘相关列 / `latest_price_date` 仍恒为 `null`，估值仍来自 `index_valuation`。

### 近期 `sync_runs`（按 job，含历史名）

| job_name                           | success  | failed / partial     | 最近成功（UTC） |
| ---------------------------------- | -------- | -------------------- | --------------- |
| `sync_hongsehuojian_fill_validate` | 53       | 3 failed             | 2026-07-31      |
| `sync_etf_kline_yfinance`          | 23       | 9 failed             | 2026-07-30      |
| `sync_official_cross_check`        | 15       | 3 failed + 6 partial | 2026-07-30      |
| `sync_fx_rates_frankfurter` 等旧名 | 有历史行 | —                    | 已停用，仅留痕  |
| `sync_etf_kline_baostock` 等旧名   | 有历史行 | —                    | 已停用，仅留痕  |

## 实体关系

> **外键 vs 软关联**：真 FK 仅 `index_industry_weights.index_code` → `indices.code`、`index_daily_metrics.index_code` → `indices.code`、`index_top_holdings.index_code` → `indices.code`（均为 `ON DELETE CASCADE`）。
> `etf_pool.tracking_index_code`、`index_valuation.tracking_index_code`、`etf_daily.etf_code` ↔ `etf_pool.etf_code`、`sync_runs.index_codes[]` 均为按代码的逻辑关联，**库中无 FK**。

```mermaid
erDiagram
    indices ||--o{ index_industry_weights : "FK index_code"
    indices ||--o{ index_daily_metrics : "FK index_code"
    indices ||--o{ index_top_holdings : "FK index_code"
    indices }o..o{ index_valuation : "软关联 tracking_index_code"
    indices }o..o{ etf_pool : "软关联 tracking_index_code"
    etf_pool }o..o{ etf_daily : "软关联 etf_code"
    sync_runs }o..o{ etf_daily : "index_codes[] 存 ETF 代码"

    sync_runs {
        bigserial id PK
        text job_name
        text status
        text_array index_codes
        jsonb meta
        jsonb error_summary
    }

    etf_pool {
        text etf_code PK
        text etf_name
        date snapshot_date
    }

    etf_daily {
        text etf_code PK
        date trade_date PK
        numeric close
        numeric close_qfq
        numeric close_hfq
        text price_source
    }

    index_daily_metrics {
        text index_code PK
        date trade_date PK
        numeric close
        numeric pe_ttm
        numeric pb
        text price_source
        text valuation_source
    }

    index_top_holdings {
        text index_code PK
        date as_of_date PK
        smallint holding_rank PK
        text security_code
        text security_name
        numeric weight_pct
        text source
    }

```

---

## 指数表

旧全市场 TuShare `sync_indices` 链路已删除。**`index_daily_prices` 已删除**（`20260718_drop_index_daily_prices.sql`）。**`index_daily_metrics`** 已收录于 `schema.sql` / `20260721_add_index_daily_metrics.sql`（与已删的日线表职责不同：合入 close + PE/PB，且目前仅沪深 300 有数据）。红色火箭 job `sync_hongsehuojian_fill_validate`（见 [hongsehuojian-fill-validate.md](./hongsehuojian-fill-validate.md)）可 ensure `indices`、upsert `index_valuation` / `index_daily_metrics`，并以红色火箭主源刷新 `index_industry_weights`。`index_daily_valuations` 已删除；指数视图估值仍挂 `index_valuation`（视图收盘相关列仍恒为 null，**未**改挂 `index_daily_metrics`）。

### `indices` — 指数元数据

| 列名                      | 类型          | 约束                                                                             | 说明                                                      |
| ------------------------- | ------------- | -------------------------------------------------------------------------------- | --------------------------------------------------------- |
| `code`                    | `text`        | **PK**；`^[A-Z0-9]{2,12}\.(SH\|SZ\|CSI\|HI\|NASDAQ\|OTH)$`                       | 指数代码（含交易所后缀；含跨境）                          |
| `name`                    | `text`        | NOT NULL                                                                         | 名称                                                      |
| `category`                | `text`        | NOT NULL；非空白                                                                 | 分类                                                      |
| `display_order`           | `integer`     | NOT NULL                                                                         | 展示排序                                                  |
| `created_at`              | `timestamptz` | NOT NULL, DEFAULT `now()`                                                        | 创建时间                                                  |
| `updated_at`              | `timestamptz` | NOT NULL, DEFAULT `now()`                                                        | 更新时间                                                  |
| `valuation_status`        | `text`        | NOT NULL, DEFAULT `'unknown'`；CHECK ∈ `reliable` / `unknown` / `not_applicable` | 估值可用性状态（**Live 列**；本仓库 `schema.sql` 未收录） |
| `valuation_status_reason` | `text`        | 可空                                                                             | 状态原因；注释约定：禁止把数据源失败自动解释为不适用      |
| `valuation_source`        | `text`        | 可空                                                                             | 实际指数级估值来源；禁止成分股聚合或代理指数              |
| `valuation_checked_at`    | `timestamptz` | 可空                                                                             | 最近一次估值可用性检查时间                                |

### `index_daily_metrics` — 指数日指标

> DDL 见 `schema.sql` 与 `migrations/20260721_add_index_daily_metrics.sql`。表注释：指数日指标（收盘点位、PE TTM、PB）。与已删除的 `index_daily_prices` 不同：同一主键下可同时存点位与估值字段。估值主写：`sync_hongsehuojian_fill_validate`。收盘另由 `sync_index_levels` 按 `INDEX_LEVEL_SPECS` 写入跟踪指数（只更新 `close` / `price_source`）。创业板R `399606.SZ` 走东方财富日线。

| 列名               | 类型          | 约束                                | 说明                                              |
| ------------------ | ------------- | ----------------------------------- | ------------------------------------------------- |
| `index_code`       | `text`        | **PK**；FK → `indices.code` CASCADE | 指数代码                                          |
| `trade_date`       | `date`        | **PK**                              | 交易日                                            |
| `close`            | `numeric`     | 可空；CHECK `> 0` 或 null           | 收盘点位                                          |
| `pe_ttm`           | `numeric`     | 可空；CHECK `> 0` 或 null           | 市盈率 TTM                                        |
| `pb`               | `numeric`     | 可空；CHECK `> 0` 或 null           | 市净率                                            |
| `price_source`     | `text`        | 可空                                | 收盘点位最终采用来源（live 多为 `hongsehuojian`） |
| `valuation_source` | `text`        | 可空                                | PE/PB 最终采用来源                                |
| `updated_at`       | `timestamptz` | NOT NULL, DEFAULT `now()`           | 更新时间                                          |

**额外 CHECK：** `num_nonnulls(close, pe_ttm, pb) > 0`（至少有一个指标非空）。

**索引：** `idx_index_daily_metrics_trade_date`：`(trade_date DESC)`

**RLS：** `index_daily_metrics_select_anon` / `index_daily_metrics_select_authenticated`（`USING (true)`；由 `20260721_add_index_daily_metrics.sql` 幂等补齐）。

### `index_industry_weights` — 指数行业权重

| 列名            | 类型            | 约束                                | 说明                   |
| --------------- | --------------- | ----------------------------------- | ---------------------- |
| `index_code`    | `text`          | **PK**；FK → `indices.code` CASCADE | 指数代码               |
| `as_of_date`    | `date`          | **PK**                              | 权重生效日             |
| `sw_level`      | `text`          | **PK**；CHECK ∈ `sw1`/`sw2`/`sw3`   | 申万一级 / 二级 / 三级 |
| `industry_name` | `text`          | **PK**                              | 行业名称               |
| `weight_pct`    | `numeric(10,4)` | NOT NULL；CHECK `(0, 100]`          | 权重占比（%）          |
| `created_at`    | `timestamptz`   | NOT NULL, DEFAULT `now()`           | 创建时间               |
| `updated_at`    | `timestamptz`   | NOT NULL, DEFAULT `now()`           | 更新时间               |

**索引：** `idx_index_industry_weights_as_of_date`：`(as_of_date DESC)`

写入：红色火箭按指数 **删旧写新**（最新一期 sw1/sw2/sw3）。

### `index_top_holdings` — 指数前十大持仓

> DDL 见 `schema.sql` 与 `migrations/20261207_index_top_holdings.sql`。两处都把建表和公开读权限放在同一步里。
> 每只指数每个数据日十行，同一期的证券代码不重复；当前 15 只：中证官网 14 只、国证官网 1 只。国证的成分明细不回显指数，创业板指和创业板R 的回包一模一样，所以国证这边只留创业板R。名单在 `sync_index_top_holdings.py` 的 `INDEX_HOLDING_SPECS`。回填前 `indices` 里要已有这 15 只父记录（收盘同步会补上，基线不播种）。

| 列名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `index_code` | `text` | **PK**；FK → `indices.code` CASCADE | 指数代码，带交易所后缀 |
| `as_of_date` | `date` | **PK** | 数据日：官网给出的日期，不用运行当天冒充 |
| `holding_rank` | `smallint` | **PK**；CHECK `1` 到 `10` | 名次 |
| `security_code` | `text` | NOT NULL；非空白；与指数、数据日唯一 | 证券代码 |
| `security_name` | `text` | NOT NULL；非空白 | 证券简称，已去掉交易所用来对齐的空格 |
| `weight_pct` | `numeric(6,2)` | NOT NULL；CHECK `(0, 100]` | 官网公布的权重（%），两位小数 |
| `precise_weight` | `double precision` | 可空；CHECK `(0, 100]` 或 null | 中证给的未取整权重（%），用来算前十合计；国证为空 |
| `industry_name` | `text` | 可空 | 官网给出的行业 |
| `source` | `text` | NOT NULL；CHECK ∈ `csindex` / `cnindex` | 写入来源 |
| `created_at` | `timestamptz` | NOT NULL, DEFAULT `now()` | 这一期第一次写入的时间；后来修订同一期时保留 |
| `updated_at` | `timestamptz` | NOT NULL, DEFAULT `now()` | 最近一次写入的时间 |

**索引：** `idx_index_top_holdings_latest`：`(index_code, as_of_date DESC, holding_rank ASC)`，对应网站「一只指数最新一个数据日的十行」的读法。

**写入：** `sync_index_top_holdings` 按指数、按数据日 **删旧写新**，十行在同一个事务里，并先拿这一期的事务锁，避免本地回填和闹钟同时插同一批。网站把不足十行的最新一天当作没有数据，所以不能只写一部分。库里的内容和要写的逐行相同时不动它（闹钟重试时不会把同一期反复重写）。内容有变化时整批重写，`created_at` 仍用这一期第一次写入的时间。

**RLS：** `index_top_holdings_select_anon` / `index_top_holdings_select_authenticated`（`USING (true)`；由 `20261207_index_top_holdings.sql` 幂等补齐）。

**权限：** `anon`、`authenticated` 只有 SELECT。Supabase 默认把 `public` 下新表的全部表权限给这两个角色，迁移里全部收回、只留 SELECT，和只放读的行级安全是两道防线。收回和重新授予写在同一个语句块里，重跑迁移不会出现短暂读不到的空档。写入只走 `sync_index_top_holdings`（`DATABASE_URL` 连接）。

**闹钟：** `migrations/20261207_dispatch_index_top_holdings_from_db.sql`，工作日北京时间 19:30 / 20:30 / 21:30 拿当天的（和其他定时任务同一组时点），09:40 / 10:40 补前一工作日的那一期；15 只指数这一天都是十行、且十个证券代码互不相同，才不再叫。回填完成后再启用闹钟。

### 视图 `index_latest_snapshot`

按 `indices.display_order` 输出估值快照。**当前定义仍未读取 `index_daily_metrics`**，故收盘相关列恒为 null。

| 列名                                                               | 来源                             | 说明                       |
| ------------------------------------------------------------------ | -------------------------------- | -------------------------- |
| `code` / `name` / `category` / `display_order`                     | `indices`                        | 元数据                     |
| `as_of_date` / `close` / `history_high` / `drawdown_from_high_pct` | 常量 `null`                      | 视图未改挂日指标表         |
| `pe_ttm`                                                           | `index_valuation.current_pe_ttm` | 当日 PE                    |
| `pe_ttm_avg_5y` / `pe_ttm_avg_10y`                                 | 同快照表                         | 近 5y / 10y PE 均值        |
| `valuation_as_of_date`                                             | `index_valuation.trade_date`     | 估值日期                   |
| `pe_percentile_*` / `pb*`                                          | 常量 `null`                      | 已无日估值表，分位不再计算 |

### 视图 `index_detail_snapshot`

| 列名                                           | 说明                                            |
| ---------------------------------------------- | ----------------------------------------------- |
| `code` / `name` / `category` / `display_order` | 元数据                                          |
| `latest_price_date`                            | 恒为 `null`（视图未改挂 `index_daily_metrics`） |
| `latest_valuation_date`                        | `index_valuation.trade_date`                    |
| `latest_industry_date`                         | `max(index_industry_weights.as_of_date)`        |

---

### `sync_runs` — 同步任务执行记录

| 列名            | 类型          | 约束                      | 说明                                                                      |
| --------------- | ------------- | ------------------------- | ------------------------------------------------------------------------- |
| `id`            | `bigserial`   | **PK**                    | 自增主键                                                                  |
| `job_name`      | `text`        | NOT NULL                  | 如 `sync_etf_kline_yfinance`；历史 run 可能仍为 `sync_etf_kline_baostock` |
| `status`        | `text`        | NOT NULL                  | `running` / `success` / `partial` / `failed`                              |
| `started_at`    | `timestamptz` | NOT NULL, DEFAULT `now()` | 开始时间                                                                  |
| `finished_at`   | `timestamptz` | 可空                      | 结束时间                                                                  |
| `index_codes`   | `text[]`      | NOT NULL, DEFAULT `'{}'`  | **历史命名遗留**：本 run 标的代码（ETF 为 6 位）                          |
| `success_codes` | `text[]`      | NOT NULL, DEFAULT `'{}'`  | 成功代码                                                                  |
| `failure_count` | `integer`     | NOT NULL, DEFAULT `0`     | 失败数量                                                                  |
| `success_count` | `integer`     | NOT NULL, DEFAULT `0`     | 成功数量                                                                  |
| `error_summary` | `jsonb`       | NOT NULL, DEFAULT `'[]'`  | 失败详情                                                                  |
| `meta`          | `jsonb`       | NOT NULL, DEFAULT `'{}'`  | 结构化运行上下文（mode、pool_size、adj 结果等）                           |
| `created_at`    | `timestamptz` | NOT NULL, DEFAULT `now()` | 创建时间                                                                  |

---

## ETF 表结构详情

### `etf_pool` — ETF 当前池主数据

> 原名 `etf_pool_snapshots`（2026-07-15 更名）。主键仅为 `etf_code` → **当前池**（每标的一行），**不是**按日多版本历史快照。读池必须 **全表直读**，禁止 `where snapshot_date = max(...)`。列名 `snapshot_date` 表示「元数据最近刷新日」，非快照版本键。
>
> `tracking_index_code` 回填见 `migrations/20260716_backfill_etf_pool_tracking_index.sql`（job 仍只读本表；元数据补齐用迁移/SQL）。池组成调整见 `migrations/20260717_etf_pool_replace_medical_drop_metals_nev.sql`、`migrations/20260718_drop_sse50_etf_510050.sql`、`migrations/20260718_drop_pv_etf_515790.sql`、`migrations/20260718_etf_pool_swap_bank_semi_ai_for_it_div.sql` 与 `migrations/20260731_add_hang_seng_consumption_etf_513970.sql`（新增恒生消费 ETF `513970`；当前池断言 **19** 只）。出池标的关联行情清理见 `migrations/20260717_purge_removed_etf_related_data.sql`。不在池内的残留指数清理见 `migrations/20260718_purge_orphan_indices.sql`。**增删 ETF 须同步增删其独占跟踪指数**（见 `.cursor/rules/etf-pool-index-lifecycle.mdc`）。跨境指数（`*.HI` / `H*.CSI` / `NASDAQ` / `OTH`）可进 `etf_pool` 与 `indices`（live 约束已放宽）。

| 列名                    | 类型          | 约束                         | 说明                                   |
| ----------------------- | ------------- | ---------------------------- | -------------------------------------- |
| `etf_code`              | `text`        | **PK**                       | 6 位数字，无交易所后缀                 |
| `etf_name`              | `text`        | NOT NULL                     | 名称                                   |
| `category`              | `text`        | NOT NULL                     | 分类                                   |
| `direction`             | `text`        | 可空                         | 方向标签                               |
| `source`                | `text`        | NOT NULL, DEFAULT `'预计算'` | 数据来源                               |
| `tracking_index_code`   | `text`        | 可空                         | 跟踪指数代码                           |
| `tracking_index_name`   | `text`        | 可空                         | 跟踪指数名称                           |
| `aum_yi`                | `numeric`     | 可空                         | 规模（亿元）                           |
| `avg_daily_turnover_yi` | `numeric`     | 可空                         | 日均成交额（亿元）                     |
| `premium_discount`      | `numeric`     | 可空                         | 折溢价                                 |
| `expense_ratio`         | `numeric`     | 可空                         | 管理费率                               |
| `snapshot_date`         | `date`        | NOT NULL                     | 该标的池信息最近刷新日（可跨行不一致） |
| `updated_at`            | `timestamptz` | NOT NULL, DEFAULT `now()`    | 更新时间                               |

**索引：** `etf_pool_snapshot_date_idx`：`(snapshot_date DESC)`

---

### `etf_daily` — ETF 日行情

| 列名                                              | 类型            | 约束                      | 说明                                                                                                                                                                                                                           |
| ------------------------------------------------- | --------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `etf_code`                                        | `text`          | **PK**                    | ETF 代码                                                                                                                                                                                                                       |
| `trade_date`                                      | `date`          | **PK**                    | 交易日                                                                                                                                                                                                                         |
| `open/high/low/close`                             | `numeric`       | close NOT NULL            | **不复权** OHLC                                                                                                                                                                                                                |
| `volume`                                          | `numeric`       | 可空                      | 成交量（**手**）                                                                                                                                                                                                               |
| `open_qfq` / `high_qfq` / `low_qfq` / `close_qfq` | `numeric(18,4)` | 可空                      | 前复权 OHLC                                                                                                                                                                                                                    |
| `open_hfq` / `high_hfq` / `low_hfq` / `close_hfq` | `numeric(18,4)` | 可空                      | 后复权 OHLC                                                                                                                                                                                                                    |
| `price_source`                                    | `text`          | 可空                      | 不复权 OHLC/volume 来源：`yfinance`（主写）/ `hongsehuojian`（红色火箭补缺 INSERT）/ `sse`（上交所官网纠偏）/ `adj_gap_fill`（历史缺复权回填）；`sse`/`szse` 时主写 UPSERT 不覆盖该行 OHLC；`adj_check` 仍可刷复权列、不改本列 |
| `updated_at`                                      | `timestamptz`   | NOT NULL, DEFAULT `now()` | **价格侧**新鲜度                                                                                                                                                                                                               |

> 已删除闲置列（job 从不写）：`nav` / `premium_rate` / `fund_size` / `listing_days` / `bid_price` / `ask_price`（`20260722_drop_etf_daily_idle_columns.sql`）。成交额列删除见 `20260717_drop_etf_daily_amount_columns.sql`。

**索引：** `etf_daily_trade_date_idx`：`(trade_date DESC)`

### `fund_nav_daily` — 场外基金单位净值

| 列名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `fund_code` | `text` | **PK** | 6 位基金代码。当前写 `004752`、`502010`、`022424`、`162412` |
| `nav_date` | `date` | **PK** | 净值日期，上海日历日。领域名 `FundNav.date` |
| `unit_nav` | `numeric` | NOT NULL, `> 0` | 单位净值 |
| `source` | `text` | NOT NULL | 当前为 `eastmoney` |
| `updated_at` | `timestamptz` | NOT NULL, DEFAULT `now()` | 最近一次写入 |

公开页只读：`anon` 与 `authenticated` 有 SELECT。写入只走 `sync_fund_nav`。

**索引：** `fund_nav_daily_nav_date_idx`：`(nav_date DESC)`

---

### `fx_rates` — 已下线

日频汇率表与 `sync_fx_rates_frankfurter` job **已移除**。DDL 曾见于 `20260710_cockpit_ledger_and_fx_rates.sql`；删除见 `20260721_drop_fx_rates.sql`。驾驶舱跨币种折算需另起数据源。`sync_runs` 中可能仍有历史 `sync_fx_rates_frankfurter` 行。

---

### `index_valuation` — 跟踪指数估值

按跟踪指数各一行；红色火箭 job 可 **upsert** 刷新（当日 PE + 5y/10y 均值）。不存日估值序列。

| 列名                  | 类型          | 约束                      | 说明             |
| --------------------- | ------------- | ------------------------- | ---------------- |
| `tracking_index_code` | `text`        | **PK**                    | 跟踪指数代码     |
| `trade_date`          | `date`        | NOT NULL                  | 估值数据日期     |
| `current_pe_ttm`      | `numeric`     | 可空                      | 当前 PE（TTM）   |
| `pe_ttm_avg_5y`       | `numeric`     | 可空                      | 近 5 年 PE 均值  |
| `pe_ttm_avg_10y`      | `numeric`     | 可空                      | 近 10 年 PE 均值 |
| `updated_at`          | `timestamptz` | NOT NULL, DEFAULT `now()` | 更新时间         |

---

## 数据流

### ETF 日 K（本仓库）

```
etf_pool（只读，全表）
    │
    ▼
yfinance（Yahoo；海外 runner 可用）
    │
    ├─ full / incremental → etf_daily（三种价 + price_source=yfinance；跳过已 sse/szse 行）
    ├─ adj_check          → etf_daily（仅 UPDATE *_qfq/*_hfq；含官网纠偏行，不改 OHLC/price_source）
    └─ sync_runs + artifacts/sync_etf_kline_summary.json → Bark

红色火箭（见 hongsehuojian-fill-validate.md）
    ├─ INSERT-only → etf_daily（price_source=hongsehuojian；不覆盖已有行）
    ├─ INSERT-only → indices（ensure）
    ├─ upsert → index_valuation（当日 PE + 5y/10y 均值）
    ├─ coalesce upsert → index_daily_metrics（PE/PB；可选 close）
    └─ replace → index_industry_weights（按指数删旧写新）

官网校验（见 official-cross-check.md；默认只读比对）
    ├─ 上交所 yunhq → vs etf_daily OHLC（`--from-pool` 覆盖池内全部 5xxxxx）
    └─ 中证 index-perf → vs index_valuation.current_pe_ttm
       （单标的模式；`--from-pool` 默认跳过指数）
       （--apply-official --yes 才 UPDATE mismatch → price_source=sse，此后主写锁定）
```

同步入口：

- 价格：`python -m scheduled_tasks.jobs.sync_etf_kline_yfinance`（workflow：`同步 ETF 日 K 到 Supabase`）
- 红色火箭 / 指数估值：`python -m scheduled_tasks.jobs.sync_hongsehuojian_fill_validate`（workflow：`同步指数估值到 Supabase`；写 `index_valuation` + `index_daily_metrics`）
- 官网校验：`python -m scheduled_tasks.jobs.sync_official_cross_check`（见 [official-cross-check.md](./official-cross-check.md)）

---

## 初始化与维护

```bash
# 新库（表 DDL + 当前指数视图；不含账本表。前十大持仓在基线里和只读权限同一步生效，其余共享表的行级安全仍由下面的迁移补）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/schema.sql

# 共享表 RLS 函数（新库与已有库均需；历史文件会建账本 12 表，下一行立刻 drop）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260710_cockpit_ledger_and_fx_rates.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260820_drop_cockpit_ledger.sql
# 补 etf_pool authenticated 只读（幂等；新库 schema 建 etf_pool 时旧版 20260710 可能漏配）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_etf_pool_authenticated_read.sql
# 指数日指标表 + 公开读 RLS（新库若已跑最新 schema.sql 仍建议执行以补 RLS）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260721_add_index_daily_metrics.sql
# 网格计算器保存表（新库与已有库均需；与账本 drop 独立）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260807_grid_strategies.sql
# 指数前十大持仓表 + 公开读 RLS（幂等，整份一个事务，不要拆开，也不要再套 --single-transaction）
# 新库基线已经带上这张表和只读权限；已有库靠这一份补上。
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20261207_index_top_holdings.sql &&
# 启用闹钟之前先做完回填，顺序同 README 第 7 步：
# indices 里 15 只父记录都要在（基线不播种；收盘同步补上。399606.SZ 要先成功跑过一次指数收盘，否则外键会整只回滚），
# 再把官网当前这一期写进去。缺了这一步，闹钟启用后网站仍要等到下一档才看得到已有快照。
# 回填退出码不是 0 就停在这里，整块粘贴也不会继续登记闹钟。后面的其他迁移不受影响。
python3 -m scheduled_tasks.jobs.sync_index_top_holdings &&
# 指数前十大持仓的闹钟。要等 sync-index-top-holdings.yml 合并进 main 之后再跑。
# 前提是 20261108 的两份闹钟迁移已经跑过：20261108_dispatch_index_levels_from_db.sql 建了 private schema、
# pg_cron、pg_net，20261108_dispatch_remaining_jobs_from_db.sql 建了 private.github_workflow_dispatch。
# 这份自己有事务（取消旧档和重新登记一起提交）。单独执行，不要再套 --single-transaction。
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20261207_dispatch_index_top_holdings_from_db.sql
# 把闹钟统一到一组时点（已经按旧时点登记过闹钟的库）。只改登记的时间，自己有事务。
# 单独执行，不要再套 --single-transaction。时点名单见 README 开头，由 tests/test_alarm_slots.py 守着。
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20261208_unify_alarm_slots.sql
# 下线汇率表（幂等；Live 若已 drop 则为 no-op）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260721_drop_fx_rates.sql

# —— 以下为已有库升级（新库若已跑最新 schema.sql，多数可跳过；以各文件头注释为准）——

# rename + 复权列等（幂等）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260709_etf_rename_and_adj_columns.sql

# etf_pool_snapshots → etf_pool
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260715_rename_etf_pool_snapshots_to_etf_pool.sql

# 清理废弃对象（旧库）：成交额列 + 闲置净值侧列 + trade_calendar
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260717_drop_etf_daily_amount_columns.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260722_drop_etf_daily_idle_columns.sql
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260717_drop_trade_calendar.sql

# etf_pool.tracking_index_code 回填
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260716_backfill_etf_pool_tracking_index.sql

# 表/列中文注释（幂等；Dashboard 列 Description 可见）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260716_add_chinese_comments.sql

# 池组成调整（医疗 159828→512170 等）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260717_etf_pool_replace_medical_drop_metals_nev.sql

# 出池标的关联行情清理
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260717_purge_removed_etf_related_data.sql

# 出池上证50 ETF 510050 + 清理独占指数 000016.SH
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_drop_sse50_etf_510050.sql

# 出池光伏 ETF 515790 + 清理独占指数 931151.CSI
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_drop_pv_etf_515790.sql

# 出池银行/半导体/AI，入池全指信息 + 红利低波100（断言 18 只）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_etf_pool_swap_bank_semi_ai_for_it_div.sql

# 入池恒生消费 ETF 513970 + 恒生消费指数（池断言调整为 19 只）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260731_add_hang_seng_consumption_etf_513970.sql

# 幂等补齐 159915，入池 563360 + 中证 A500 指数（池断言调整为 20 只）
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f src/scheduled_tasks/models/migrations/20260928_add_etfs_159915_563360.sql

# 清理不在当前池的残留 indices（+ index_valuation；行业权重 CASCADE）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_purge_orphan_indices.sql

# 回填 2025-10-24 ETF 缺复权列
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_backfill_etf_daily_adj_20251024.sql

# 删除指数日线表
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260718_drop_index_daily_prices.sql

# 删除 index_daily_valuations；重建指数视图挂估值表
# （新库若已跑最新 schema.sql 则无需；旧库必跑；须在 rename_drop_snapshots 之前）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260717_drop_index_daily_valuations.sql

# 历史步骤：去掉 `_snapshots` 后缀，etf_valuation_snapshots→etf_valuation
# （新库若已跑最新 schema.sql + 最新 cockpit migration 则无需；旧库必跑）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260717_rename_drop_snapshots_suffix.sql

# 名实相符：etf_valuation→index_valuation（保留数据、RLS、GRANT 与视图依赖）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260719_rename_etf_valuation_to_index_valuation.sql

# 收录 index_daily_metrics（若上面初始化段已跑可跳过）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260721_add_index_daily_metrics.sql

# 下线 fx_rates（若上面初始化段已跑可跳过）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260721_drop_fx_rates.sql

# 下线驾驶舱账本 12 表（若上面初始化段已跑可跳过）
psql "$DATABASE_URL" -f src/scheduled_tasks/models/migrations/20260820_drop_cockpit_ledger.sql
```

`CREATE TABLE IF NOT EXISTS` **不会**给已存在表加列或改名；已有库必须以 migrations 为准。

列名保持英文；中文说明通过 PostgreSQL `COMMENT ON` 挂在表/列上（见 `20260716_add_chinese_comments.sql`），覆盖共享行情表、家庭财务表及指数视图（账本 12 表注释在 drop 后为 no-op）。

---

## 常用查询

```sql
select id, job_name, status, started_at, finished_at, success_count, failure_count, meta
from sync_runs
where job_name in (
  'sync_etf_kline_yfinance',
  'sync_etf_kline_baostock',  -- 重命名前的历史 run
  'sync_fx_rates_frankfurter',  -- 已下线，仅历史留痕
  'sync_hongsehuojian_fill_validate'
)
order by started_at desc
limit 20;
```

```sql
select etf_code, etf_name, category, tracking_index_code, aum_yi, snapshot_date
from etf_pool
order by etf_code;
```

```sql
select etf_code, trade_date, close, close_qfq, close_hfq, volume, price_source
from etf_daily
where etf_code = '510300'
order by trade_date desc
limit 30;
```

```sql
-- fx_rates 已下线；确认表不存在
select to_regclass('public.fx_rates');  -- 期望 null
```

```sql
-- 指数前十大持仓：每个数据日应是 15 只 × 10 行；哪一天不满就是哪几只还没拿到
select as_of_date, count(distinct index_code) as indices, count(*) as rows
from index_top_holdings
group by as_of_date
order by as_of_date desc
limit 10;
```

```sql
-- 指数最新价 + 估值快照（视图；收盘列仍为 null）
select code, name, as_of_date, close, pe_ttm, pe_ttm_avg_5y, pe_ttm_avg_10y,
       valuation_as_of_date
from index_latest_snapshot
order by display_order;

select tracking_index_code, trade_date, current_pe_ttm, pe_ttm_avg_5y, pe_ttm_avg_10y
from index_valuation
order by tracking_index_code;

select index_code, as_of_date, sw_level, industry_name, weight_pct
from index_industry_weights
where index_code = '399989.SZ'
order by sw_level, weight_pct desc;

-- 指数日指标（目前主要是沪深300；由红色火箭写入）
select index_code, trade_date, close, pe_ttm, pb, price_source, valuation_source
from index_daily_metrics
where index_code = '000300.SH'
order by trade_date desc
limit 30;

-- 池 vs 跟踪指数覆盖缺口
select i.code,
       exists (select 1 from index_valuation v where v.tracking_index_code = i.code) as has_valuation,
       exists (select 1 from index_industry_weights w where w.index_code = i.code) as has_industry,
       exists (select 1 from index_daily_metrics m where m.index_code = i.code) as has_daily_metrics
from indices i
order by i.code;
```

---

## 相关文档

- [Supabase 验证指南](./supabase-verification.md)
- [红色火箭补缺 / 校验](./hongsehuojian-fill-validate.md)
- [未来 stock-view 集成说明](./future-stock-view-integration.md)
