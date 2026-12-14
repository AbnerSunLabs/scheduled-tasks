-- 收紧数据库闹钟判停条件，避免单只哨兵或手工单标的成功屏蔽全池定时任务：
-- 1. 指数收盘：检查全部 16 只 A 股指数当天收盘，不再只看 000905.SH
-- 2. ETF 早盘：传 backfill_prev_day='true'，且仅认全池（codes_source='pool'）成功记录
-- 3. ETF 晚盘：检查 etf_pool 全池有效标的当天收盘，不再只看 510300
-- 4. 周日复权巡检：仅认全池（codes_source='pool'）成功记录
-- 5. 官网双源校验：仅认全池（from_pool=true）成功记录

create or replace function private.dispatch_index_level_sync()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  session_day date;
  expected_codes constant text[] := array[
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
    '399006.SZ',
    '399606.SZ',
    '000300.SH',
    '000852.SH'
  ];
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

  if (
    select count(distinct index_code)
    from public.index_daily_metrics
    where index_code = any(expected_codes)
      and trade_date = session_day
      and close is not null
  ) = cardinality(expected_codes) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-index-levels.yml',
    jsonb_build_object('session_date', to_char(session_day, 'YYYY-MM-DD'))
  );
end;
$$;

create or replace function private.dispatch_etf_kline_morning()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  session_day date;
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

  if exists (
    select 1
    from public.sync_runs
    where job_name = 'sync_etf_kline_yfinance'
      and status = 'success'
      and meta->>'mode' = 'incremental'
      and coalesce(meta->>'codes_source', 'pool') = 'pool'
      and meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')
      and coalesce((meta->>'backfill_prev_day')::boolean, false) is true
      and coalesce((meta->>'require_end_date')::boolean, false) is true
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-etf-kline.yml',
    jsonb_build_object(
      'mode', 'incremental',
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'backfill_prev_day', 'true',
      'force', 'false'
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
  session_day date;
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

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
      'force', 'false'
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
  session_day date;
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

  if exists (
    select 1
    from public.sync_runs
    where job_name = 'sync_etf_kline_yfinance'
      and status = 'success'
      and meta->>'mode' = 'adj_check'
      and coalesce(meta->>'codes_source', 'pool') = 'pool'
      and (started_at at time zone 'Asia/Shanghai')::date = session_day
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-etf-kline.yml',
    jsonb_build_object('mode', 'adj_check', 'force', 'false')
  );
end;
$$;

create or replace function private.dispatch_official_cross_check()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  session_day date;
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

  if exists (
    select 1
    from public.sync_runs
    where job_name = 'sync_official_cross_check'
      and status = 'success'
      and coalesce((meta->>'from_pool')::boolean, false) is true
      and meta->>'session_date' = to_char(session_day, 'YYYY-MM-DD')
      and coalesce((meta->>'require_end_date')::boolean, false) is true
  ) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-official-cross-check.yml',
    jsonb_build_object(
      'mode', 'incremental',
      'session_date', to_char(session_day, 'YYYY-MM-DD'),
      'from_pool', 'true',
      'etf_code', '512170',
      'lookback_bars', '30'
    )
  );
end;
$$;

revoke all on function private.dispatch_index_level_sync() from public;
revoke all on function private.dispatch_etf_kline_morning() from public;
revoke all on function private.dispatch_etf_kline_evening() from public;
revoke all on function private.dispatch_etf_adj_check() from public;
revoke all on function private.dispatch_official_cross_check() from public;

grant execute on function private.dispatch_index_level_sync() to postgres;
grant execute on function private.dispatch_etf_kline_morning() to postgres;
grant execute on function private.dispatch_etf_kline_evening() to postgres;
grant execute on function private.dispatch_etf_adj_check() to postgres;
grant execute on function private.dispatch_official_cross_check() to postgres;
