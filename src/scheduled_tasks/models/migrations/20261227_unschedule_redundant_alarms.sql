-- 精简冗余与无效定时闹钟（共取消 7 档，线上保留 6 个核心任务 / 18 档）：
-- 1. 下线官网双源校验定时（dispatch-official-cross-check-2030/2130）：
--    ETF 日 K 主源已切至红色火箭，官网双源校验保留手动按需执行即可。
-- 2. 下线 ETF 日 K 早盘补跑（dispatch-etf-kline-0940/1040）：
--    16:00 首档已稳定全齐，且晚间有 19:15/20:15 重试及次日 16:00 回看 5 天兜底。
-- 3. 下线指数前十大持仓晚间档（dispatch-index-top-holdings-1930/2030/2130）：
--    中证/国证官网晚间尚未更新完毕导致高频 partial，保留次工作日早盘 09:40/10:40 即可一次全齐。

begin;

do $$
declare
  job_name text;
begin
  foreach job_name in array array[
    'dispatch-official-cross-check-2030',
    'dispatch-official-cross-check-2130',
    'dispatch-etf-kline-0940',
    'dispatch-etf-kline-1040',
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

commit;
