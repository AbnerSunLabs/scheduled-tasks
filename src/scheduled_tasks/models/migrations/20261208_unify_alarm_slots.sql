-- 定时闹钟统一到一组时点：能同时跑的任务放在同一个时点，不再各占各的时间。库时钟是 UTC，没有夏令时。
-- 改动前后（北京时间，工作日）：
--   ETF 当日日 K   16:00 / 16:30 / 17:00  → 16:00；没拿到时到晚间三档里重试
--   沪深300估值    19:15 / 20:15 / 21:15  → 19:30 / 20:30 / 21:30
--   官网双源校验   20:00 / 21:00          → 20:30 / 21:30，比对上一档取数写进库的结果
-- ETF 补前一交易日（09:40 / 10:40）、指数收盘（19:30 / 20:30 / 21:30）、周日复权巡检（10:00 / 11:00）不变。
-- 只改登记的时间。各个函数里「今天做过了就不再叫」的判断不动。
-- 取消旧档和重新登记在同一个事务里。重跑中途断开时，原来的档还在。
-- 单独执行这一份，不要再套 --single-transaction：里面的 commit 会把外层事务提前提交。

begin;

do $$
declare
  job_name text;
begin
  foreach job_name in array array[
    'dispatch-etf-kline-1630',
    'dispatch-etf-kline-1700',
    'dispatch-etf-kline-1930',
    'dispatch-etf-kline-2030',
    'dispatch-etf-kline-2130',
    'dispatch-index-valuation-1915',
    'dispatch-index-valuation-2015',
    'dispatch-index-valuation-2115',
    'dispatch-index-valuation-1930',
    'dispatch-index-valuation-2030',
    'dispatch-index-valuation-2130',
    'dispatch-official-cross-check-2000',
    'dispatch-official-cross-check-2100',
    'dispatch-official-cross-check-2030',
    'dispatch-official-cross-check-2130'
  ]
  loop
    if exists (select 1 from cron.job where jobname = job_name) then
      perform cron.unschedule(job_name);
    end if;
  end loop;
end;
$$;

-- 北京时间 19:30 / 20:30 / 21:30：ETF 当日日 K 没在 16:00 拿到时在这里重试。
select cron.schedule('dispatch-etf-kline-1930', '30 11 * * 1-5', $$select private.dispatch_etf_kline_evening()$$);
select cron.schedule('dispatch-etf-kline-2030', '30 12 * * 1-5', $$select private.dispatch_etf_kline_evening()$$);
select cron.schedule('dispatch-etf-kline-2130', '30 13 * * 1-5', $$select private.dispatch_etf_kline_evening()$$);

-- 北京时间 19:30 / 20:30 / 21:30：沪深300估值。
select cron.schedule('dispatch-index-valuation-1930', '30 11 * * 1-5', $$select private.dispatch_index_valuation()$$);
select cron.schedule('dispatch-index-valuation-2030', '30 12 * * 1-5', $$select private.dispatch_index_valuation()$$);
select cron.schedule('dispatch-index-valuation-2130', '30 13 * * 1-5', $$select private.dispatch_index_valuation()$$);

-- 北京时间 20:30 / 21:30：官网双源校验，比对上一档取数写进库的结果。
select cron.schedule('dispatch-official-cross-check-2030', '30 12 * * 1-5', $$select private.dispatch_official_cross_check()$$);
select cron.schedule('dispatch-official-cross-check-2130', '30 13 * * 1-5', $$select private.dispatch_official_cross_check()$$);

commit;
