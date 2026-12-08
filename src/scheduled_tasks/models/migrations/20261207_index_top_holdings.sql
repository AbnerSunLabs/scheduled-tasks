-- 指数前十大持仓。每只指数每个数据日十行，保留每日历史。当前 16 只：中证官网 14 只、国证官网 2 只。
-- 主写：sync_index_top_holdings（一只指数一个数据日整批替换，十行在同一个事务里）。
-- 网站（stock-charts）只读：每次取一只指数最新一个数据日的十行。最新一天不足十行时网站按没有数据
-- 处理，所以十行必须一起写、不能只写一部分。
-- 幂等：Live 已有表时 CREATE IF NOT EXISTS 为 no-op；仍补索引、COMMENT、公开读 RLS。
-- 整份放在一个事务里。用 psql -f 逐条执行时，建表、行级安全和只读授权要么一起生效，
-- 要么全部撤销。不要再在外面套 --single-transaction，这一份自己会提交。

begin;

create table if not exists public.index_top_holdings (
  index_code text not null references public.indices(code) on delete cascade,
  as_of_date date not null,
  holding_rank smallint not null,
  security_code text not null,
  security_name text not null,
  weight_pct numeric(6,2) not null,
  precise_weight double precision,
  industry_name text,
  source text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (index_code, as_of_date, holding_rank),
  constraint index_top_holdings_rank_range check (holding_rank between 1 and 10),
  constraint index_top_holdings_weight_positive check (weight_pct > 0),
  constraint index_top_holdings_weight_cap check (weight_pct <= 100),
  constraint index_top_holdings_precise_weight_range check (
    precise_weight is null or (precise_weight > 0 and precise_weight <= 100)
  ),
  constraint index_top_holdings_source_known check (source in ('csindex', 'cnindex')),
  constraint index_top_holdings_code_not_blank check (length(btrim(security_code)) > 0),
  constraint index_top_holdings_name_not_blank check (length(btrim(security_name)) > 0),
  constraint index_top_holdings_security_unique unique (index_code, as_of_date, security_code)
);

-- 网站的读法：一只指数按数据日倒序、名次正序取十行。主键的排序方向和它相反，所以另建这个索引
create index if not exists idx_index_top_holdings_latest
  on public.index_top_holdings (index_code, as_of_date desc, holding_rank asc);

comment on table public.index_top_holdings is '指数前十大持仓（官网给的最新一期，按数据日保留）';
comment on column public.index_top_holdings.index_code is '指数代码，带交易所后缀（FK → indices.code）';
comment on column public.index_top_holdings.as_of_date is '数据日：官网给出的日期，不用运行当天冒充';
comment on column public.index_top_holdings.holding_rank is '名次，1 到 10';
comment on column public.index_top_holdings.security_code is '证券代码';
comment on column public.index_top_holdings.security_name is '证券简称，去掉交易所用来对齐的空格';
comment on column public.index_top_holdings.weight_pct is '官网公布的权重（%），两位小数';
comment on column public.index_top_holdings.precise_weight is '中证给的未取整权重（%），用来算前十合计；国证为空';
comment on column public.index_top_holdings.industry_name is '官网给出的行业';
comment on column public.index_top_holdings.source is '写入来源：csindex（中证官网）或 cnindex（国证官网）';
comment on column public.index_top_holdings.created_at is '这一期第一次写入的时间；修订同一期时保留';
comment on column public.index_top_holdings.updated_at is '最近写入时间';

do $$
begin
  if to_regclass('public.index_top_holdings') is null then
    return;
  end if;

  if exists (
    select 1
    from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public'
      and p.proname = 'cockpit_apply_public_read'
  ) then
    perform public.cockpit_apply_public_read('public.index_top_holdings');
  else
    alter table public.index_top_holdings enable row level security;
    drop policy if exists index_top_holdings_select_anon on public.index_top_holdings;
    create policy index_top_holdings_select_anon
      on public.index_top_holdings for select to anon using (true);
    drop policy if exists index_top_holdings_select_authenticated on public.index_top_holdings;
    create policy index_top_holdings_select_authenticated
      on public.index_top_holdings for select to authenticated using (true);
    grant select on public.index_top_holdings to anon, authenticated;
  end if;
end $$;

-- Supabase 默认把 public 下新表的全部表权限给 anon 和 authenticated。这张表对它们只读：
-- 全部收回，只留 SELECT。和上面只放读的行级安全是两道防线，哪怕哪天行级安全被关掉，匿名也写不进来。
-- 两条放在同一个语句块里：用 psql 逐条执行时一次提交，重跑不会出现短暂读不到的空档。
-- 写入只走 DATABASE_URL 连接（postgres 角色），不受影响。
do $$
begin
  revoke all on public.index_top_holdings from anon, authenticated;
  grant select on public.index_top_holdings to anon, authenticated;
end $$;

-- 表已经建过、当时还没有「同一期证券不重复」这条约束时补上。新建的表在建表语句里已经有了。
do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conrelid = 'public.index_top_holdings'::regclass
      and conname = 'index_top_holdings_security_unique'
  ) then
    alter table public.index_top_holdings
      add constraint index_top_holdings_security_unique
      unique (index_code, as_of_date, security_code);
  end if;
end $$;

commit;
