-- 出池并清理博时标普 500ETF（513500）及其独占跟踪指数 SPX.OTH（幂等、单事务原子核验）。
-- 删除 indices 时，外键 ON DELETE CASCADE 会级联清理 index_daily_metrics、
-- index_industry_weights 与 index_top_holdings 中对应 SPX.OTH 的行。
-- 若删除 513500 后仍有其他 ETF 引用 SPX.OTH，立即抛错回滚整笔事务，绝不留下半套指数数据。

begin;

delete from public.etf_pool
where etf_code = '513500';

delete from public.etf_daily
where etf_code = '513500';

do $$
declare
  remaining_refs integer;
begin
  select count(*)
  into remaining_refs
  from public.etf_pool
  where tracking_index_code = 'SPX.OTH';

  if remaining_refs > 0 then
    raise exception 'cannot drop SPX.OTH: % remaining etf_pool row(s) still reference it', remaining_refs;
  end if;
end;
$$;

delete from public.index_valuation
where tracking_index_code = 'SPX.OTH';

delete from public.indices
where code = 'SPX.OTH';

commit;
