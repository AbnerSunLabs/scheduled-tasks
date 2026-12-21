-- 西安楼市数据看板 5 张表（官方共享只读 4 张 + 小区成交记录 1 张）。
-- 主写：scheduled-tasks 的 sync_xian_real_estate（通过 DATABASE_URL / postgres 角色写入）。
-- 网站（stock-charts）只读：仅允许已登录用户（authenticated）SELECT，收回 anon 全部权限。
-- 幂等：整份放在一个事务里，重跑安全。

begin;

-- 1. 国家统计局 70 城二手住宅价格指数（历期）
create table if not exists public.real_estate_nbs_70city (
  ym text not null,
  city text not null,
  all_mom numeric(6,2),
  all_yoy numeric(6,2),
  mid_mom numeric(6,2),
  mid_yoy numeric(6,2),
  base_year smallint not null,
  published_date date,
  source_url text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (ym, city),
  constraint real_estate_nbs_70city_ym_fmt check (ym ~ '^\d{4}-\d{2}$'),
  constraint real_estate_nbs_70city_city_not_blank check (length(btrim(city)) > 0),
  constraint real_estate_nbs_70city_base_year_valid check (base_year in (2010, 2015, 2020, 2025))
);

create index if not exists idx_real_estate_nbs_70city_city_ym
  on public.real_estate_nbs_70city (city, ym asc);

comment on table public.real_estate_nbs_70city is '国家统计局 70 城二手住宅价格指数（环比、同比与 90-144㎡ 分类）';

-- 2. 西安住建局存量房 / 二手住宅月度网签
create table if not exists public.real_estate_xian_zjj_monthly (
  ym text not null primary key,
  total_area_wan_sqm numeric(10,2),
  res_units integer not null,
  res_area_wan_sqm numeric(10,2) not null,
  published_date date,
  source_url text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint real_estate_xian_zjj_ym_fmt check (ym ~ '^\d{4}-\d{2}$'),
  constraint real_estate_xian_zjj_units_positive check (res_units > 0),
  constraint real_estate_xian_zjj_area_positive check (res_area_wan_sqm > 0)
);

comment on table public.real_estate_xian_zjj_monthly is '西安市住建局月度存量房及二手住宅网签量（套均面积只用住宅面积除以住宅套数）';

-- 3. 全国银行间同业拆借中心 LPR 月度报价
create table if not exists public.real_estate_lpr_monthly (
  ym text not null primary key,
  published_date date not null,
  lpr_1y numeric(5,2) not null,
  lpr_5y numeric(5,2) not null,
  source_url text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint real_estate_lpr_ym_fmt check (ym ~ '^\d{4}-\d{2}$'),
  constraint real_estate_lpr_1y_positive check (lpr_1y > 0 and lpr_1y < 20),
  constraint real_estate_lpr_5y_positive check (lpr_5y > 0 and lpr_5y < 20)
);

comment on table public.real_estate_lpr_monthly is '全国银行间同业拆借中心 LPR 月度报价（1 年期与 5 年期以上）';

-- 4. 西安市公共资源交易中心住宅及商住用地成交明细
create table if not exists public.real_estate_xian_land_deals (
  deal_date date not null,
  ym text not null,
  parcel_code text not null,
  district text not null,
  location text not null default '',
  land_use text not null default '',
  area_mu numeric(10,2) not null,
  max_gfa_sqm numeric(12,1),
  deal_price_wan numeric(12,1) not null,
  floor_price_yuan integer,
  buyer text not null default '',
  source_url text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (deal_date, parcel_code),
  constraint real_estate_xian_land_ym_fmt check (ym ~ '^\d{4}-\d{2}$'),
  constraint real_estate_xian_land_area_positive check (area_mu > 0),
  constraint real_estate_xian_land_price_positive check (deal_price_wan > 0),
  constraint real_estate_xian_land_fp_positive check (floor_price_yuan is null or floor_price_yuan > 0)
);

create index if not exists idx_real_estate_xian_land_ym
  on public.real_estate_xian_land_deals (ym desc, district);

comment on table public.real_estate_xian_land_deals is '西安市公共资源交易中心已成交住宅及商住用地明细';

-- 5. 小区二手房成交记录（按截图导入）
create table if not exists public.real_estate_community_deals (
  id bigserial primary key,
  deal_date date not null,
  ym text not null,
  community_name text not null,
  area_sqm numeric(6,1) not null,
  total_price_wan numeric(8,1) not null,
  unit_price_yuan integer not null,
  unit_price_approx boolean not null default true,
  layout text not null default '',
  source text not null default '西安房小团',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint real_estate_community_deals_ym_fmt check (ym ~ '^\d{4}-\d{2}$'),
  constraint real_estate_community_deals_area_positive check (area_sqm > 0),
  constraint real_estate_community_deals_total_positive check (total_price_wan > 0),
  constraint real_estate_community_deals_unit_positive check (unit_price_yuan > 0),
  constraint real_estate_community_deals_unique unique (
    source, community_name, deal_date, area_sqm, total_price_wan, layout
  )
);

create index if not exists idx_real_estate_community_deals_date
  on public.real_estate_community_deals (deal_date desc, community_name);

comment on table public.real_estate_community_deals is '重点小区二手房成交记录（个人提供的西安房小团截图导入）';

-- 统一行级安全与最小权限：
-- 1) 4 张官方公开表：允许 anon 和 authenticated 只读 SELECT（无写入权限）
-- 2) 小区成交记录表：仅允许 authenticated 只读 SELECT，收回 anon 全部权限
do $$
declare
  tbl text;
begin
  foreach tbl in array array[
    'real_estate_nbs_70city',
    'real_estate_xian_zjj_monthly',
    'real_estate_lpr_monthly',
    'real_estate_xian_land_deals'
  ]
  loop
    execute format('alter table public.%I enable row level security', tbl);
    execute format('drop policy if exists %I on public.%I', tbl || '_select_authenticated', tbl);
    execute format('drop policy if exists %I on public.%I', tbl || '_select_public', tbl);
    execute format(
      'create policy %I on public.%I for select to anon, authenticated using (true)',
      tbl || '_select_public',
      tbl
    );
    execute format('revoke all on public.%I from public, anon, authenticated', tbl);
    execute format('grant select on public.%I to anon, authenticated', tbl);
  end loop;

  alter table public.real_estate_community_deals enable row level security;
  drop policy if exists real_estate_community_deals_select_public on public.real_estate_community_deals;
  drop policy if exists real_estate_community_deals_select_authenticated on public.real_estate_community_deals;
  create policy real_estate_community_deals_select_authenticated
    on public.real_estate_community_deals for select to authenticated using (true);
  revoke all on public.real_estate_community_deals from public, anon, authenticated;
  grant select on public.real_estate_community_deals to authenticated;
end $$;

commit;
