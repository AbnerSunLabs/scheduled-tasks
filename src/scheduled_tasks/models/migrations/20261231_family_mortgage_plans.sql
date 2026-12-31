-- 家庭财务：房贷计算器单用户主方案表（组合贷 / 纯商贷 / 纯公积金）
-- 目标库：Supabase Postgres
-- 幂等：可重复执行
-- 权限：owner（auth.uid() = user_id）+ 家庭财务白名单（public.is_family_access_allowed()）

begin;

create table if not exists public.family_mortgage_plans (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users (id) on delete cascade,
  schema_version integer not null default 1,
  name text not null default '默认房贷方案',
  loan_mode text not null default 'combo',
  commercial_config jsonb not null,
  provident_config jsonb not null,
  rate_changes jsonb not null default '[]'::jsonb,
  prepayments jsonb not null default '[]'::jsonb,
  include_history_prepayments boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint family_mortgage_plans_user_id_unique unique (user_id),
  constraint family_mortgage_plans_schema_version_positive check (schema_version >= 1),
  constraint family_mortgage_plans_name_nonempty check (char_length(trim(name)) > 0),
  constraint family_mortgage_plans_loan_mode_valid check (loan_mode in ('combo', 'commercial', 'provident')),
  constraint family_mortgage_plans_commercial_config_object check (jsonb_typeof(commercial_config) = 'object'),
  constraint family_mortgage_plans_provident_config_object check (jsonb_typeof(provident_config) = 'object'),
  constraint family_mortgage_plans_rate_changes_array check (jsonb_typeof(rate_changes) = 'array'),
  constraint family_mortgage_plans_prepayments_array check (jsonb_typeof(prepayments) = 'array')
);

comment on table public.family_mortgage_plans is
  '家庭财务房贷计算器主方案（每账号唯一）；存储商贷/公积金配置、利率调整节点与提前还款记录';
comment on column public.family_mortgage_plans.user_id is '所属用户 ID（每账号唯一，支持原子 UPSERT）';
comment on column public.family_mortgage_plans.schema_version is '配置 JSON 结构版本号（便于后续兼容升级）';
comment on column public.family_mortgage_plans.loan_mode is '贷款类型：combo（组合贷）/ commercial（纯商贷）/ provident（纯公积金）';
comment on column public.family_mortgage_plans.commercial_config is '商业贷款合同参数 JSON';
comment on column public.family_mortgage_plans.provident_config is '公积金贷款合同参数 JSON';
comment on column public.family_mortgage_plans.rate_changes is '手工利率调整记录列表 JSON';
comment on column public.family_mortgage_plans.prepayments is '提前还款记录列表 JSON（区分历史 history 与计划 planned）';
comment on column public.family_mortgage_plans.include_history_prepayments is '是否将历史提前还款记录计入计算';

alter table public.family_mortgage_plans enable row level security;

drop policy if exists family_mortgage_plans_select_own on public.family_mortgage_plans;
drop policy if exists family_mortgage_plans_insert_own on public.family_mortgage_plans;
drop policy if exists family_mortgage_plans_update_own on public.family_mortgage_plans;
drop policy if exists family_mortgage_plans_delete_own on public.family_mortgage_plans;

create policy family_mortgage_plans_select_own
  on public.family_mortgage_plans
  for select to authenticated
  using ((select auth.uid()) = user_id and public.is_family_access_allowed());

create policy family_mortgage_plans_insert_own
  on public.family_mortgage_plans
  for insert to authenticated
  with check ((select auth.uid()) = user_id and public.is_family_access_allowed());

create policy family_mortgage_plans_update_own
  on public.family_mortgage_plans
  for update to authenticated
  using ((select auth.uid()) = user_id and public.is_family_access_allowed())
  with check ((select auth.uid()) = user_id and public.is_family_access_allowed());

create policy family_mortgage_plans_delete_own
  on public.family_mortgage_plans
  for delete to authenticated
  using ((select auth.uid()) = user_id and public.is_family_access_allowed());

create or replace function public.set_family_mortgage_plans_updated_at()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  new.updated_at := clock_timestamp();
  return new;
end;
$$;

drop trigger if exists family_mortgage_plans_set_updated_at on public.family_mortgage_plans;
create trigger family_mortgage_plans_set_updated_at
  before insert or update on public.family_mortgage_plans
  for each row
  execute function public.set_family_mortgage_plans_updated_at();

revoke all on public.family_mortgage_plans from public, anon;
grant select, insert, update, delete on public.family_mortgage_plans to authenticated;

commit;
