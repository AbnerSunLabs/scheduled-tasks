-- 西安楼市数据看板：重点小区租赁成交记录表。
-- 主写：scheduled-tasks 的 sync_xian_real_estate（通过 DATABASE_URL / postgres 角色写入）。
-- 网站（stock-charts）只读：仅允许已登录用户（authenticated）SELECT，收回 anon 全部权限。
-- 幂等：整份放在一个事务里，重跑安全。

begin;

create table if not exists public.real_estate_community_rentals (
  id bigserial primary key,
  deal_date date not null,
  ym text not null,
  community_name text not null,
  listing_id text not null default '',
  area_sqm numeric(6,2) not null,
  list_rent_yuan integer,
  deal_rent_yuan integer not null,
  layout text not null default '',
  floor_info text not null default '',
  orientation text not null default '',
  source text not null default '链家/贝壳租赁',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint real_estate_community_rentals_ym_fmt check (ym ~ '^\d{4}-\d{2}$'),
  constraint real_estate_community_rentals_community_not_blank check (length(btrim(community_name)) > 0),
  constraint real_estate_community_rentals_area_positive check (area_sqm > 0),
  constraint real_estate_community_rentals_list_rent_positive check (list_rent_yuan is null or list_rent_yuan > 0),
  constraint real_estate_community_rentals_deal_rent_positive check (deal_rent_yuan > 0),
  constraint real_estate_community_rentals_unique unique (
    source, community_name, deal_date, listing_id, area_sqm, deal_rent_yuan, floor_info
  )
);

create index if not exists idx_real_estate_community_rentals_date
  on public.real_estate_community_rentals (deal_date desc, community_name);

comment on table public.real_estate_community_rentals is '重点小区住宅租赁成交记录（按截图导入，用于租赁追踪与租售比分析）';
comment on column public.real_estate_community_rentals.deal_date is '成交日期（仅月度汇总截图按当月月末占位）';
comment on column public.real_estate_community_rentals.ym is '成交年月（YYYY-MM）';
comment on column public.real_estate_community_rentals.community_name is '小区标准名称（如 中海天谷时代）';
comment on column public.real_estate_community_rentals.listing_id is '平台房源编号（如 链家/贝壳房源号）';
comment on column public.real_estate_community_rentals.area_sqm is '建筑面积（㎡，保留两位小数）';
comment on column public.real_estate_community_rentals.list_rent_yuan is '挂牌月租金（元/月）';
comment on column public.real_estate_community_rentals.deal_rent_yuan is '实际成交月租金（元/月）';
comment on column public.real_estate_community_rentals.layout is '户型（如 3室2厅1厨2卫）';
comment on column public.real_estate_community_rentals.floor_info is '楼层信息（如 中/26）';
comment on column public.real_estate_community_rentals.orientation is '朝向（如 南/北）';
comment on column public.real_estate_community_rentals.source is '数据来源标识';

alter table public.real_estate_community_rentals enable row level security;
drop policy if exists real_estate_community_rentals_select_public on public.real_estate_community_rentals;
drop policy if exists real_estate_community_rentals_select_authenticated on public.real_estate_community_rentals;
create policy real_estate_community_rentals_select_authenticated
  on public.real_estate_community_rentals for select to authenticated using (true);
revoke all on public.real_estate_community_rentals from public, anon, authenticated;
grant select on public.real_estate_community_rentals to authenticated;

commit;
