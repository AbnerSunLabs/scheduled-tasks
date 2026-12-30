-- 指数收盘派发判停口径切换：迁出东方财富并下线标普 500（SPX.OTH），全池共 19 只指数。
-- - 14 只中证 A 股指数当天有 price_source='csindex' 的非空收盘
-- - 2 只红色火箭 A 股指数（399006.SZ、399606.SZ）当天有 price_source='hongsehuojian' 的非空收盘
-- - 3 只非 A 股指数（HSI.HI/HSHCI.HI=hongsehuojian、USDCNH.OTH=sina）
--   当天有匹配 price_source 的非空收盘；或当日尚无错源收盘且同日收盘后定时运行已记入匹配来源的 success_codes
-- 保留 is_last_slot 末档告警标记与既有 cron.job 时点。

create or replace function private.dispatch_index_level_sync()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  is_last_slot boolean;
  csindex_ashare_codes constant text[] := array[
    '000905.SH',
    '000510.SH',
    '000922.SH',
    '399989.SZ',
    '000991.SH',
    '000990.SH',
    '000942.SH',
    '000815.SH',
    '399971.SZ',
    '000993.SH',
    '399975.SZ',
    '930955.CSI',
    '000300.SH',
    '000852.SH'
  ];
  hongsehuojian_ashare_codes constant text[] := array[
    '399006.SZ',
    '399606.SZ'
  ];
  non_ashare_specs constant text[][] := array[
    array['HSI.HI', 'hongsehuojian'],
    array['HSHCI.HI', 'hongsehuojian'],
    array['USDCNH.OTH', 'sina']
  ];
  non_ashare_done integer;
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档 21:30，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '21:25';

  select count(*)
  into non_ashare_done
  from (
    select
      non_ashare_specs[i][1] as code,
      non_ashare_specs[i][2] as expected_source
    from generate_subscripts(non_ashare_specs, 1) as s(i)
  ) spec
  where exists (
    select 1
    from public.index_daily_metrics m
    where m.index_code = spec.code
      and m.trade_date = session_day
      and m.close is not null
      and m.price_source = spec.expected_source
  ) or (
    not exists (
      select 1
      from public.index_daily_metrics m_conflict
      where m_conflict.index_code = spec.code
        and m_conflict.trade_date = session_day
        and m_conflict.close is not null
        and m_conflict.price_source is distinct from spec.expected_source
    )
    and exists (
      select 1
      from public.sync_runs r
      where r.job_name = 'sync_index_levels'
        and r.status in ('success', 'partial')
        and r.meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')
        and coalesce((r.meta->>'require_session_date')::boolean, false) is true
        and coalesce((r.meta->>'post_close_session')::boolean, false) is true
        and spec.code = any(r.success_codes)
        and r.meta->'price_sources'->>spec.code = spec.expected_source
    )
  );

  if (
    select count(distinct index_code)
    from public.index_daily_metrics
    where index_code = any(csindex_ashare_codes)
      and trade_date = session_day
      and close is not null
      and price_source = 'csindex'
  ) = cardinality(csindex_ashare_codes)
  and (
    select count(distinct index_code)
    from public.index_daily_metrics
    where index_code = any(hongsehuojian_ashare_codes)
      and trade_date = session_day
      and close is not null
      and price_source = 'hongsehuojian'
  ) = cardinality(hongsehuojian_ashare_codes)
  and non_ashare_done = array_length(non_ashare_specs, 1) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-index-levels.yml',
    jsonb_build_object(
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

revoke all on function private.dispatch_index_level_sync() from public;
grant execute on function private.dispatch_index_level_sync() to postgres;
