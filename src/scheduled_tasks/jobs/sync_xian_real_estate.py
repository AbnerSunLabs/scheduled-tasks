"""西安楼市官方数据同步任务入口。

支持增量同步（周日定时）与全量历史回填，并记录 sync_runs。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from scheduled_tasks import db
from scheduled_tasks.real_estate.community_seed import (
    load_seed_community_deals,
    load_seed_community_rentals,
)
from scheduled_tasks.real_estate.lpr_client import fetch_lpr_history
from scheduled_tasks.real_estate.nbs_70city import fetch_nbs_70city_history
from scheduled_tasks.real_estate.repository import (
    upsert_community_deals,
    upsert_community_rentals,
    upsert_lpr_monthly,
    upsert_nbs_70city,
    upsert_xian_land_deals,
    upsert_xian_zjj_monthly,
)
from scheduled_tasks.real_estate.xian_land import fetch_xian_land_deals
from scheduled_tasks.real_estate.xian_zjj import fetch_xian_zjj_history

logger = logging.getLogger(__name__)
JOB_NAME = "sync_xian_real_estate"
SOURCE_KEYS = ("nbs_70city", "xian_zjj", "lpr", "xian_land")
SUMMARY_PATH = Path("artifacts/sync_xian_real_estate_summary.json")


def _write_summary(payload: dict) -> None:
    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    SUMMARY_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def run_sync(*, database_url: str, mode: str = "incremental", seed_community: bool = False, session_date: str = "") -> int:
    """执行西安楼市数据同步，返回退出码（0 成功，1 存在失败源）。"""
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    clean_session_date = session_date.strip() or today.isoformat()
    meta = {
        "mode": mode,
        "session_date": clean_session_date,
        "seed_community": seed_community,
        "counts": {},
    }
    success_sources: list[str] = []
    failures: list[dict[str, str]] = []
    run_id: int | None = None

    try:
        with db.connect(database_url) as conn:
            run_id = db.create_sync_run(conn, JOB_NAME, SOURCE_KEYS, meta=meta)

            # 1. 国家统计局 70 城
            try:
                max_pages = 80 if mode == "full" else 4
                nbs_rows = fetch_nbs_70city_history(max_index_pages=max_pages)
                count = upsert_nbs_70city(conn, nbs_rows)
                meta["counts"]["nbs_70city"] = count
                success_sources.append("nbs_70city")
                logger.info("nbs_70city synced: %d rows", count)
            except Exception as exc:
                conn.rollback()
                failures.append({"code": "nbs_70city", "error": str(exc)})
                logger.exception("nbs_70city failed")

            # 2. 西安住建局月度网签
            try:
                zjj_rows = fetch_xian_zjj_history(max_pages=8 if mode == "full" else 2)
                count = upsert_xian_zjj_monthly(conn, zjj_rows)
                meta["counts"]["xian_zjj"] = count
                success_sources.append("xian_zjj")
                logger.info("xian_zjj synced: %d rows", count)
            except Exception as exc:
                conn.rollback()
                failures.append({"code": "xian_zjj", "error": str(exc)})
                logger.exception("xian_zjj failed")

            # 3. 中国货币网 LPR
            try:
                start_year = 2019 if mode == "full" else max(2019, today.year - 1)
                lpr_rows = fetch_lpr_history(start_year=start_year, end_year=today.year)
                count = upsert_lpr_monthly(conn, lpr_rows)
                meta["counts"]["lpr"] = count
                success_sources.append("lpr")
                logger.info("lpr synced: %d rows", count)
            except Exception as exc:
                conn.rollback()
                failures.append({"code": "lpr", "error": str(exc)})
                logger.exception("lpr failed")

            # 4. 西安公共资源交易中心住宅用地成交
            try:
                land_start = (
                    "2020-01-01" if mode == "full" else (today - timedelta(days=120)).isoformat()
                )
                land_rows = fetch_xian_land_deals(
                    start_date=land_start, end_date=today.isoformat()
                )
                count = upsert_xian_land_deals(conn, land_rows)
                meta["counts"]["xian_land"] = count
                success_sources.append("xian_land")
                logger.info("xian_land synced: %d rows", count)
            except Exception as exc:
                conn.rollback()
                failures.append({"code": "xian_land", "error": str(exc)})
                logger.exception("xian_land failed")

            # 5. 可选：幂等导入小区二手房成交与租赁成交种子数据
            if seed_community:
                try:
                    seed_rows = load_seed_community_deals()
                    count = upsert_community_deals(conn, seed_rows)
                    meta["counts"]["community_seed"] = count
                    logger.info("community_seed synced: %d rows", count)
                except Exception as exc:
                    conn.rollback()
                    failures.append({"code": "community_seed", "error": str(exc)})
                    logger.exception("community_seed failed")

                try:
                    rental_rows = load_seed_community_rentals()
                    rental_count = upsert_community_rentals(conn, rental_rows)
                    meta["counts"]["community_rentals_seed"] = rental_count
                    logger.info("community_rentals_seed synced: %d rows", rental_count)
                except Exception as exc:
                    conn.rollback()
                    failures.append({"code": "community_rentals_seed", "error": str(exc)})
                    logger.exception("community_rentals_seed failed")

            db.finish_sync_run(conn, run_id, success_sources, failures, meta=meta)
    except Exception as exc:
        failures.append({"code": "*", "error": str(exc)})
        raise
    finally:
        status = "success"
        if failures and success_sources:
            status = "partial"
        elif failures:
            status = "failed"
        _write_summary(
            {
                "job": JOB_NAME,
                "mode": mode,
                "session_date": clean_session_date,
                "run_id": run_id,
                "status": status,
                "success_sources": success_sources,
                "failure_sources": [f["code"] for f in failures],
                "errors": failures,
                "counts": meta["counts"],
            }
        )

    return 0 if not failures else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="同步西安楼市官方数据到 Supabase")
    parser.add_argument("--mode", choices=("incremental", "full"), default="incremental")
    parser.add_argument("--seed-community", action="store_true", help="同时幂等导入小区二手房成交与租赁种子数据")
    parser.add_argument("--session-date", default=os.environ.get("SESSION_DATE", ""))
    args = parser.parse_args(argv)

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        logger.error("Missing DATABASE_URL environment variable")
        return 2
    return run_sync(
        database_url=database_url,
        mode=args.mode,
        seed_community=args.seed_community,
        session_date=args.session_date,
    )


if __name__ == "__main__":
    sys.exit(main())
