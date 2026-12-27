-- ETF 日 K 主源从 yfinance 切换为红色火箭（sync_etf_kline_hongsehuojian）。
-- 仅更新早盘补数与周日复权巡检两个闹钟函数里判停所查的 sync_runs.job_name；
-- cron 时点与登记名单保持不变（见 tests/test_alarm_slots.py）。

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
    where job_name = 'sync_etf_kline_hongsehuojian'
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
    jsonb_build_object('mode', 'adj_check', 'force', 'false')
  );
end;
$$;
