"""西安楼市 6 张表的幂等 UPSERT 持久化辅助函数。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from psycopg import Connection

from scheduled_tasks.real_estate.community_seed import CommunityDealRow, CommunityRentalRow
from scheduled_tasks.real_estate.lpr_client import LprMonthlyRow
from scheduled_tasks.real_estate.nbs_70city import Nbs70CityRow
from scheduled_tasks.real_estate.xian_land import XianLandDealRow
from scheduled_tasks.real_estate.xian_zjj import XianZjjMonthlyRow


def upsert_nbs_70city(conn: Connection[dict[str, Any]], rows: Sequence[Nbs70CityRow]) -> int:
    """幂等写入国家统计局 70 城二手住宅价格指数。"""
    if not rows:
        return 0
    sql = """
        insert into public.real_estate_nbs_70city (
            ym, city, all_mom, all_yoy, mid_mom, mid_yoy, base_year, published_date, source_url, updated_at
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        on conflict (ym, city) do update set
            all_mom = excluded.all_mom,
            all_yoy = excluded.all_yoy,
            mid_mom = excluded.mid_mom,
            mid_yoy = excluded.mid_yoy,
            base_year = excluded.base_year,
            published_date = excluded.published_date,
            source_url = excluded.source_url,
            updated_at = now()
    """
    params = [
        (r.ym, r.city, r.all_mom, r.all_yoy, r.mid_mom, r.mid_yoy, r.base_year, r.published_date, r.source_url)
        for r in rows
    ]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(rows)


def upsert_xian_zjj_monthly(conn: Connection[dict[str, Any]], rows: Sequence[XianZjjMonthlyRow]) -> int:
    """幂等写入西安住建局月度网签数据。"""
    if not rows:
        return 0
    sql = """
        insert into public.real_estate_xian_zjj_monthly (
            ym, total_area_wan_sqm, res_units, res_area_wan_sqm, published_date, source_url, updated_at
        )
        values (%s, %s, %s, %s, %s, %s, now())
        on conflict (ym) do update set
            total_area_wan_sqm = excluded.total_area_wan_sqm,
            res_units = excluded.res_units,
            res_area_wan_sqm = excluded.res_area_wan_sqm,
            published_date = excluded.published_date,
            source_url = excluded.source_url,
            updated_at = now()
    """
    params = [
        (r.ym, r.total_area_wan_sqm, r.res_units, r.res_area_wan_sqm, r.published_date, r.source_url)
        for r in rows
    ]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(rows)


def upsert_lpr_monthly(conn: Connection[dict[str, Any]], rows: Sequence[LprMonthlyRow]) -> int:
    """幂等写入中国货币网 LPR 月度报价。"""
    if not rows:
        return 0
    sql = """
        insert into public.real_estate_lpr_monthly (
            ym, published_date, lpr_1y, lpr_5y, source_url, updated_at
        )
        values (%s, %s, %s, %s, %s, now())
        on conflict (ym) do update set
            published_date = excluded.published_date,
            lpr_1y = excluded.lpr_1y,
            lpr_5y = excluded.lpr_5y,
            source_url = excluded.source_url,
            updated_at = now()
    """
    params = [(r.ym, r.published_date, r.lpr_1y, r.lpr_5y, r.source_url) for r in rows]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(rows)


def upsert_xian_land_deals(conn: Connection[dict[str, Any]], rows: Sequence[XianLandDealRow]) -> int:
    """幂等写入西安住宅及商住用地成交明细。"""
    if not rows:
        return 0
    sql = """
        insert into public.real_estate_xian_land_deals (
            deal_date, ym, parcel_code, district, location, land_use,
            area_mu, max_gfa_sqm, deal_price_wan, floor_price_yuan, buyer, source_url, updated_at
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        on conflict (deal_date, parcel_code) do update set
            ym = excluded.ym,
            district = excluded.district,
            location = excluded.location,
            land_use = excluded.land_use,
            area_mu = excluded.area_mu,
            max_gfa_sqm = excluded.max_gfa_sqm,
            deal_price_wan = excluded.deal_price_wan,
            floor_price_yuan = excluded.floor_price_yuan,
            buyer = excluded.buyer,
            source_url = excluded.source_url,
            updated_at = now()
    """
    params = [
        (
            r.deal_date, r.ym, r.parcel_code, r.district, r.location, r.land_use,
            r.area_mu, r.max_gfa_sqm, r.deal_price_wan, r.floor_price_yuan, r.buyer, r.source_url,
        )
        for r in rows
    ]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(rows)


def upsert_community_deals(conn: Connection[dict[str, Any]], rows: Sequence[CommunityDealRow]) -> int:
    """幂等写入小区二手房成交记录。"""
    if not rows:
        return 0
    sql = """
        insert into public.real_estate_community_deals (
            deal_date, ym, community_name, area_sqm, total_price_wan,
            unit_price_yuan, unit_price_approx, layout, source, updated_at
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        on conflict (source, community_name, deal_date, area_sqm, total_price_wan, layout) do update set
            ym = excluded.ym,
            unit_price_yuan = excluded.unit_price_yuan,
            unit_price_approx = excluded.unit_price_approx,
            updated_at = now()
    """
    params = [
        (
            r.deal_date, r.ym, r.community_name, r.area_sqm, r.total_price_wan,
            r.unit_price_yuan, r.unit_price_approx, r.layout, r.source,
        )
        for r in rows
    ]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(rows)


def upsert_community_rentals(conn: Connection[dict[str, Any]], rows: Sequence[CommunityRentalRow]) -> int:
    """幂等写入小区住宅租赁成交记录。"""
    if not rows:
        return 0
    sql = """
        insert into public.real_estate_community_rentals (
            deal_date, ym, community_name, listing_id, area_sqm,
            list_rent_yuan, deal_rent_yuan, layout, floor_info, orientation, source, updated_at
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        on conflict (source, community_name, deal_date, listing_id, area_sqm, deal_rent_yuan, floor_info)
        do update set
            ym = excluded.ym,
            list_rent_yuan = excluded.list_rent_yuan,
            layout = excluded.layout,
            orientation = excluded.orientation,
            updated_at = now()
    """
    params = [
        (
            r.deal_date, r.ym, r.community_name, r.listing_id, r.area_sqm,
            r.list_rent_yuan, r.deal_rent_yuan, r.layout, r.floor_info, r.orientation, r.source,
        )
        for r in rows
    ]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(rows)
