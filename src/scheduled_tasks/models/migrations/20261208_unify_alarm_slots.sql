-- 定时闹钟统一到一组时点：能同时跑的任务放在同一个时点，不再各占各的时间。库时钟是 UTC，没有夏令时。
-- 改动前后（北京时间，工作日）：
--   ETF 当日日 K   16:00 / 16:30 / 17:00  → 16:00；没拿到时到晚间三档里重试
--   官网双源校验   20:00 / 21:00          → 20:15 / 21:15，并到指数估值已有的时点上
-- 指数估值（19:15 / 20:15 / 21:15）、指数收盘（19:30 / 20:30 / 21:30）、
-- ETF 补前一交易日（09:40 / 10:40）、周日复权巡检（10:00 / 11:00）不变。
-- 指数估值不并进晚间三档：它和指数收盘都会写沪深300当天的收盘，后写的覆盖先写的。
-- 现在靠估值早一刻钟先写、指数收盘后写，让官网的收盘最后落库；并到同一档就变成看谁先跑完。
-- 官网双源校验只比对沪市 ETF 的日线（定时入口带 from-pool，会跳过指数那一半），排在 ETF 当日收盘写完之后即可。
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
    'dispatch-official-cross-check-2000',
    'dispatch-official-cross-check-2100',
    'dispatch-official-cross-check-2015',
    'dispatch-official-cross-check-2115'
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

-- 北京时间 20:15 / 21:15：官网双源校验，和指数估值同一组时点，排在 ETF 当日收盘写完之后。
select cron.schedule('dispatch-official-cross-check-2015', '15 12 * * 1-5', $$select private.dispatch_official_cross_check()$$);
select cron.schedule('dispatch-official-cross-check-2115', '15 13 * * 1-5', $$select private.dispatch_official_cross_check()$$);

commit;
