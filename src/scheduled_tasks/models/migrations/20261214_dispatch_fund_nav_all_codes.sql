-- 基金净值闹钟补齐新增的 022424 与 162412，与 sync_fund_nav.FUND_CODES 保持一致。
-- 仅当名单里全部基金当天净值均已入库时才跳过派发。

create or replace function private.dispatch_fund_nav_sync()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  session_day date;
  expected_codes constant text[] := array['004752', '502010', '022424', '162412'];
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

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
    jsonb_build_object('session_date', to_char(session_day, 'YYYY-MM-DD'))
  );
end;
$$;

revoke all on function private.dispatch_fund_nav_sync() from public;
grant execute on function private.dispatch_fund_nav_sync() to postgres;
