-- 末档 Bark 告警派发标记 + 指数收盘派发判停口径对齐：
-- 1. 7 个现役定时派发函数在 pg_cron 触发瞬间按上海时钟计算 is_last_slot，并随 workflow_dispatch inputs 传出；
--    手点工作流默认 is_last_slot=true（立即告警），延迟运行沿用原档次，不靠失败后时钟猜测。
-- 2. dispatch_index_level_sync 判停与 sync_index_levels 共用同一完成口径：
--    - 14 只中证 A 股指数当天有 price_source='csindex' 的非空收盘
--    - 2 只东财 A 股指数当天有 price_source='eastmoney' 的非空收盘
--    - 4 只非 A 股指数当天有匹配 price_source 的非空收盘，或同日收盘后定时运行（require_session_date=true 且 post_close_session=true）已记入 success_codes
--    三项全满足才跳过后续档位；否则继续派发，避免中间档静默后整晚漏跑漏报。
-- 仅替换函数定义，不改动已登记的 cron.job 时点（仍由 tests/test_alarm_slots.py 守卫）。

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
  eastmoney_ashare_codes constant text[] := array[
    '399006.SZ',
    '399606.SZ'
  ];
  non_ashare_specs constant text[][] := array[
    array['HSI.HI', 'eastmoney'],
    array['HSHCI.HI', 'eastmoney'],
    array['SPX.OTH', 'eastmoney'],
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
  ) or exists (
    select 1
    from public.sync_runs r
    where r.job_name = 'sync_index_levels'
      and r.status in ('success', 'partial')
      and r.meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')
      and coalesce((r.meta->>'require_session_date')::boolean, false) is true
      and coalesce((r.meta->>'post_close_session')::boolean, false) is true
      and spec.code = any(r.success_codes)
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
    where index_code = any(eastmoney_ashare_codes)
      and trade_date = session_day
      and close is not null
      and price_source = 'eastmoney'
  ) = cardinality(eastmoney_ashare_codes)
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

create or replace function private.dispatch_fund_nav_sync()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  is_last_slot boolean;
  expected_codes constant text[] := array['004752', '502010', '022424', '162412'];
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档 23:30，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '23:25';

  if (
    select count(distinct fund_code)
    from public.fund_nav_daily
    where fund_code = any(expected_codes)
      and nav_date = session_day
  ) = cardinality(expected_codes) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-fund-nav.yml',
    jsonb_build_object(
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

create or replace function private.dispatch_index_valuation()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  is_last_slot boolean;
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档 21:15，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '21:10';

  if exists (
    select 1
    from public.index_valuation
    where tracking_index_code = '000300.SH'
      and trade_date = session_day
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-index-valuation.yml',
    jsonb_build_object(
      'mode', 'valuation-only',
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'etf_code', '510300',
      'index_code', '000300.SH',
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

create or replace function private.dispatch_etf_kline_evening()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  is_last_slot boolean;
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档 20:15，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '20:10';

  if exists (
    select 1
    from public.etf_pool
    where etf_code not in ('512660', '159992')
  ) and not exists (
    select 1
    from public.etf_pool p
    where p.etf_code not in ('512660', '159992')
      and not exists (
        select 1
        from public.etf_daily d
        where d.etf_code = p.etf_code
          and d.trade_date = session_day
          and d.close is not null
      )
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-etf-kline.yml',
    jsonb_build_object(
      'mode', 'incremental',
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'force', 'false',
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

create or replace function private.dispatch_etf_adj_check()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  is_last_slot boolean;
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档周日 11:00，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '10:55';

  if exists (
    select 1
    from public.sync_runs
    where job_name = 'sync_etf_kline_hongsehuojian'
      and status = 'success'
      and meta->>'mode' = 'adj_check'
      and coalesce(meta->>'codes_source', 'pool') = 'pool'
      and (started_at at time zone 'Asia/Shanghai')::date = session_day
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-etf-kline.yml',
    jsonb_build_object(
      'mode', 'adj_check',
      'force', 'false',
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

create or replace function private.dispatch_index_top_holdings_morning()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  target_day date;
  is_last_slot boolean;
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档 10:40，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '10:35';
  -- 周一往前是上周五（extract(isodow) 周一是 1），其余往前一天
  target_day := session_day - case when extract(isodow from session_day) = 1 then 3 else 1 end;

  if private.index_top_holdings_complete(target_day) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-index-top-holdings.yml',
    jsonb_build_object(
      'session_date', to_char(target_day, 'YYYY-MM-DD'),
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

create or replace function private.dispatch_xian_real_estate()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  shanghai_now timestamp;
  session_day date;
  is_last_slot boolean;
begin
  shanghai_now := timezone('Asia/Shanghai', clock_timestamp());
  session_day := shanghai_now::date;
  -- 最后一档周日 11:00，提前 5 分钟作为触发阈值
  is_last_slot := shanghai_now::time >= time '10:55';

  if exists (
    select 1
    from public.sync_runs
    where job_name = 'sync_xian_real_estate'
      and status = 'success'
      and meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-xian-real-estate.yml',
    jsonb_build_object(
      'mode', 'incremental',
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'is_last_slot', case when is_last_slot then 'true' else 'false' end
    )
  );
end;
$$;

revoke all on function private.dispatch_index_level_sync() from public;
revoke all on function private.dispatch_fund_nav_sync() from public;
revoke all on function private.dispatch_index_valuation() from public;
revoke all on function private.dispatch_etf_kline_evening() from public;
revoke all on function private.dispatch_etf_adj_check() from public;
revoke all on function private.dispatch_index_top_holdings_morning() from public;
revoke all on function private.dispatch_xian_real_estate() from public;

grant execute on function private.dispatch_index_level_sync() to postgres;
grant execute on function private.dispatch_fund_nav_sync() to postgres;
grant execute on function private.dispatch_index_valuation() to postgres;
grant execute on function private.dispatch_etf_kline_evening() to postgres;
grant execute on function private.dispatch_etf_adj_check() to postgres;
grant execute on function private.dispatch_index_top_holdings_morning() to postgres;
grant execute on function private.dispatch_xian_real_estate() to postgres;
