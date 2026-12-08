-- 指数前十大持仓也由数据库叫醒，和其他定时任务一个做法：GitHub schedule 会晚几个小时，
-- 由库里的闹钟按时间戳（clock_timestamp 换成上海日期）算出要哪一天，带着日期去叫工作流。
-- 官网只给最新一期：当天的数据要当天拿到，过了那天就补不回来。
--   当晚 19:30 / 20:30 / 21:30 拿当天的，和其他定时任务同一组时点；名单里 15 只指数这一天的十行都到齐了就不再叫。
--   第二天早上 09:40 / 10:40 补前一工作日的那一期（周一补上周五），和 ETF 补前一交易日收盘同一组时点；
--   那一天不是交易日时由工作流里的交易日闸门跳过。
-- 令牌仍用 Vault：github_actions_dispatch_token。
-- 必须在 sync-index-top-holdings.yml 合并到主干之后再执行：闹钟叫的是主干上的工作流。

-- 这一天 15 只指数的十行是不是都到了。名单和 sync_index_top_holdings.py 的 INDEX_HOLDING_SPECS 一致。
create or replace function private.index_top_holdings_complete(target_day date)
returns boolean
language sql
stable
set search_path = pg_catalog, public, pg_temp
as $$
  select count(*) = 15
  from (
    select index_code
    from public.index_top_holdings
    where as_of_date = target_day
      and index_code in (
        '000905.SH', '000922.SH', '399989.SZ', '000991.SH', '000990.SH', '000942.SH', '000815.SH',
        '399971.SZ', '000993.SH', '399975.SZ', '930955.CSI', '399606.SZ',
        '000300.SH', '000852.SH', '000510.SH'
      )
    group by index_code
    having count(*) = 10
       and count(distinct security_code) = 10
  ) complete
$$;

-- 收盘后拿当天的十大权重。当天的已经到齐就不再叫。
create or replace function private.dispatch_index_top_holdings_evening()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  session_day date;
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;

  if private.index_top_holdings_complete(session_day) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-index-top-holdings.yml',
    jsonb_build_object('session_date', to_char(session_day, 'YYYY-MM-DD'))
  );
end;
$$;

-- 早上补前一工作日的那一期。前一工作日不是交易日时不用判断，工作流里的交易日闸门会跳过。
create or replace function private.dispatch_index_top_holdings_morning()
returns void
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  session_day date;
  target_day date;
begin
  session_day := (timezone('Asia/Shanghai', clock_timestamp()))::date;
  -- 周一往前是上周五（extract(isodow) 周一是 1），其余往前一天
  target_day := session_day - case when extract(isodow from session_day) = 1 then 3 else 1 end;

  if private.index_top_holdings_complete(target_day) then
    return;
  end if;

  perform private.github_workflow_dispatch(
    'sync-index-top-holdings.yml',
    jsonb_build_object('session_date', to_char(target_day, 'YYYY-MM-DD'))
  );
end;
$$;

revoke all on function private.index_top_holdings_complete(date) from public;
revoke all on function private.dispatch_index_top_holdings_evening() from public;
revoke all on function private.dispatch_index_top_holdings_morning() from public;

grant execute on function private.index_top_holdings_complete(date) to postgres;
grant execute on function private.dispatch_index_top_holdings_evening() to postgres;
grant execute on function private.dispatch_index_top_holdings_morning() to postgres;

-- 取消旧档和重新登记在同一个事务里。重跑中途断开时，原来的五档还在。
-- 单独执行这一份，不要再套 --single-transaction：里面的 commit 会把外层事务提前提交。
begin;

do $$
declare
  job_name text;
begin
  foreach job_name in array array[
    'dispatch-index-top-holdings-0940',
    'dispatch-index-top-holdings-1040',
    'dispatch-index-top-holdings-1930',
    'dispatch-index-top-holdings-2030',
    'dispatch-index-top-holdings-2130'
  ]
  loop
    if exists (select 1 from cron.job where jobname = job_name) then
      perform cron.unschedule(job_name);
    end if;
  end loop;
end;
$$;

-- 北京时间 09:40 / 10:40，补前一工作日的那一期。
select cron.schedule('dispatch-index-top-holdings-0940', '40 1 * * 1-5', $$select private.dispatch_index_top_holdings_morning()$$);
select cron.schedule('dispatch-index-top-holdings-1040', '40 2 * * 1-5', $$select private.dispatch_index_top_holdings_morning()$$);

-- 北京时间 19:30 / 20:30 / 21:30，拿当天的十大权重。
select cron.schedule('dispatch-index-top-holdings-1930', '30 11 * * 1-5', $$select private.dispatch_index_top_holdings_evening()$$);
select cron.schedule('dispatch-index-top-holdings-2030', '30 12 * * 1-5', $$select private.dispatch_index_top_holdings_evening()$$);
select cron.schedule('dispatch-index-top-holdings-2130', '30 13 * * 1-5', $$select private.dispatch_index_top_holdings_evening()$$);

commit;
