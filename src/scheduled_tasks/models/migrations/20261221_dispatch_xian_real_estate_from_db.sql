-- 西安楼市数据每周定时同步闹钟。
-- 复用周日 10:00 / 11:00（北京时间，UTC 02:00 / 03:00）槽位，与 ETF 复权巡检无写冲突；
-- 不走 A 股交易日闸门（周日照常运行）。
-- 判停：当天（按上海日期）已存在成功的 sync_xian_real_estate 运行记录则跳过 11:00 重试档。
-- 必须在 sync-xian-real-estate.yml 合并到主干之后再在线上库执行。

begin;

create or replace function private.dispatch_xian_real_estate()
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
      'session_date', to_char(session_day, 'YYYY-MM-DD')
    )
  );
end;
$$;

revoke all on function private.dispatch_xian_real_estate() from public;
grant execute on function private.dispatch_xian_real_estate() to postgres;

do $$
declare
  job_name text;
begin
  foreach job_name in array array[
    'dispatch-xian-real-estate-1000',
    'dispatch-xian-real-estate-1100'
  ]
  loop
    if exists (select 1 from cron.job where jobname = job_name) then
      perform cron.unschedule(job_name);
    end if;
  end loop;
end;
$$;

-- 北京时间周日 10:00 / 11:00（UTC 02:00 / 03:00）
select cron.schedule('dispatch-xian-real-estate-1000', '0 2 * * 0', $$select private.dispatch_xian_real_estate()$$);
select cron.schedule('dispatch-xian-real-estate-1100', '0 3 * * 0', $$select private.dispatch_xian_real_estate()$$);

commit;
