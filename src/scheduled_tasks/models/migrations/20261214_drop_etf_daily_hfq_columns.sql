-- 下线 etf_daily 后复权列（*_hfq）：仅保留不复权 OHLCV 与前复权（*_qfq）。
-- 幂等：可重复执行。代码已不再读写 *_hfq 列，上线前后执行均安全。

alter table if exists public.etf_daily
  drop column if exists open_hfq,
  drop column if exists high_hfq,
  drop column if exists low_hfq,
  drop column if exists close_hfq;
