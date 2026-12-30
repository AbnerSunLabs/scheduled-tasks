-- 出池并清理博时标普 500ETF（513500）及其独占跟踪指数 SPX.OTH（幂等）。
-- 删除 indices 时，外键 ON DELETE CASCADE 会级联清理 index_daily_metrics、
-- index_industry_weights 与 index_top_holdings 中对应 SPX.OTH 的行。

begin;

delete from public.etf_pool
where etf_code = '513500';

delete from public.etf_daily
where etf_code = '513500';

delete from public.index_valuation
where tracking_index_code = 'SPX.OTH';

delete from public.indices
where code = 'SPX.OTH'
  and not exists (
    select 1
    from public.etf_pool as p
    where p.tracking_index_code = indices.code
  );

commit;
