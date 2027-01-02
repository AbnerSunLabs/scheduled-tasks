"""重点小区二手房成交与租赁成交种子数据（含房小团截图 135 条、软西 2026-12 成交 13 条及租赁 4 条）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class CommunityDealRow:
    """小区二手房成交明细记录。"""

    deal_date: date
    ym: str
    community_name: str
    area_sqm: float
    total_price_wan: float
    unit_price_yuan: int
    unit_price_approx: bool
    layout: str
    source: str = "西安房小团"


@dataclass(frozen=True)
class CommunityRentalRow:
    """小区住宅租赁成交明细记录。"""

    deal_date: date
    ym: str
    community_name: str
    listing_id: str
    area_sqm: float
    list_rent_yuan: int | None
    deal_rent_yuan: int
    layout: str
    floor_info: str
    orientation: str
    source: str = "链家/贝壳租赁"


RAW_COMMUNITY_DEALS: tuple[dict, ...] = (
    {"name": "天谷时代", "date": "2026-10-25", "area": 133, "total": 233, "note": "3室2厅", "unitWan": 1.75, "discount": 45.5},
    {"name": "天谷时代", "date": "2026-10-20", "area": 118, "total": 201, "note": "3室2厅", "unitWan": 1.71, "discount": 17.2},
    {"name": "天谷时代", "date": "2026-10-10", "area": 128, "total": 242, "note": "3室2厅", "unitWan": 1.88, "discount": 15.5},
    {"name": "天谷时代", "date": "2026-10-08", "area": 133, "total": 232, "note": "3室2厅", "unitWan": 1.74, "discount": 37.2},
    {"name": "天谷时代", "date": "2026-10-01", "area": 118, "total": 203, "note": "3室2厅", "unitWan": 1.72, "discount": 16.5},
    {"name": "天谷时代", "date": "2026-09-27", "area": 116, "total": 194, "note": "3室2厅", "unitWan": 1.66, "discount": 11},
    {"name": "天谷时代", "date": "2026-09-25", "area": 116, "total": 201, "note": "3室2厅", "unitWan": 1.72, "discount": 17},
    {"name": "天谷时代", "date": "2026-09-16", "area": 116, "total": 207, "note": "3室2厅", "unitWan": 1.77, "discount": 21},
    {"name": "天谷时代", "date": "2026-09-13", "area": 128, "total": 228, "note": "3室2厅", "unitWan": 1.77, "discount": 40},
    {"name": "天谷时代", "date": "2026-08-23", "area": 135, "total": 229, "note": "3室2厅", "unitWan": 1.7, "discount": 16},
    {"name": "天谷时代", "date": "2026-08-10", "area": 117, "total": 216, "note": "3室2厅", "unitWan": 1.84, "discount": 18},
    {"name": "天谷时代", "date": "2026-07-25", "area": 134, "total": 260, "note": "3室2厅", "unitWan": 1.94, "discount": 38.5},
    {"name": "天谷时代", "date": "2026-07-20", "area": 117, "total": 199, "note": "3室2厅", "unitWan": 1.7, "discount": 36},
    {"name": "天谷时代", "date": "2026-06-30", "area": 133, "total": 230, "note": "3室2厅", "unitWan": 1.72, "discount": 49.5},
    {"name": "天谷时代", "date": "2026-06-01", "area": 128, "total": 245, "note": "3室2厅", "unitWan": 1.91, "discount": 8.4},
    {"name": "天谷时代", "date": "2026-03-03", "area": 128, "total": 243, "note": "3室2厅", "unitWan": 1.89, "discount": 26},
    {"name": "天谷时代", "date": "2026-03-01", "area": 116, "total": 210, "note": "3室2厅", "unitWan": 1.8, "discount": 29},
    {"name": "天谷时代", "date": "2025-12-30", "area": 116, "total": 225, "note": "3室2厅", "unitWan": 1.92, "discount": 14.5},
    {"name": "天谷时代", "date": "2025-12-28", "area": 128, "total": 242, "note": "3室2厅", "unitWan": 1.88, "discount": 38},
    {"name": "天谷时代", "date": "2025-12-27", "area": 116, "total": 209, "note": "3室2厅", "unitWan": 1.79, "discount": 20.5},
    {"name": "天谷时代", "date": "2025-11-16", "area": 134, "total": 241, "note": "3室2厅", "unitWan": 1.79, "discount": 29},
    {"name": "天谷时代", "date": "2025-10-12", "area": 117, "total": 224, "note": "3室2厅", "unitWan": 1.91, "discount": 15},
    {"name": "天谷时代", "date": "2025-09-10", "area": 116, "total": 204, "note": "3室1厅", "unitWan": 1.75, "discount": 11.1},
    {"name": "天谷时代", "date": "2025-09-03", "area": 117, "total": 220, "note": "3室2厅", "unitWan": 1.88, "discount": 16},
    {"name": "天谷时代", "date": "2025-08-26", "area": 117, "total": 237, "note": "3室2厅", "unitWan": 2.02, "discount": 8},
    {"name": "天谷时代", "date": "2025-07-30", "area": 133, "total": 272, "note": "3室1厅", "unitWan": 2.04, "discount": 17.5},
    {"name": "天谷时代", "date": "2025-06-25", "area": 116, "total": 242, "note": "3室2厅", "unitWan": 2.07, "discount": 7},
    {"name": "天谷时代", "date": "2025-02-08", "area": 116, "total": 291, "note": "3室2厅", "unitWan": 2.49, "discount": 21.2},
    {"name": "中海学仕里", "date": "2026-11-15", "area": 115, "total": 251, "note": "3室2厅", "unitWan": 2.19, "discount": 23.1},
    {"name": "中海学仕里", "date": "2026-11-10", "area": 130, "total": 286, "note": "3室1厅", "unitWan": 2.2, "discount": 25.5},
    {"name": "中海学仕里", "date": "2026-10-28", "area": 143, "total": 322, "note": "4室2厅", "unitWan": 2.25, "discount": 27.2},
    {"name": "中海学仕里", "date": "2026-10-09", "area": 113, "total": 243, "note": "3室2厅", "unitWan": 2.14, "discount": 22},
    {"name": "中海学仕里", "date": "2026-09-27", "area": 113, "total": 242, "note": "3室1厅", "unitWan": 2.14, "discount": 14},
    {"name": "中海学仕里", "date": "2026-09-24", "area": 143, "total": 321, "note": "4室2厅", "unitWan": 2.24, "discount": 19},
    {"name": "中海学仕里", "date": "2026-09-24", "area": 129, "total": 277, "note": "3室2厅", "unitWan": 2.14, "discount": 18},
    {"name": "中海学仕里", "date": "2026-08-25", "area": 113, "total": 244, "note": "3室1厅", "unitWan": 2.15, "discount": 14},
    {"name": "中海学仕里", "date": "2026-08-22", "area": 143, "total": 317, "note": "4室2厅", "unitWan": 2.21, "discount": 22},
    {"name": "中海学仕里", "date": "2026-08-16", "area": 113, "total": 252, "note": "3室2厅", "unitWan": 2.22, "discount": 20},
    {"name": "中海学仕里", "date": "2026-07-18", "area": 113, "total": 238, "note": "3室2厅", "unitWan": 2.11, "discount": 18.1},
    {"name": "中海学仕里", "date": "2026-05-31", "area": 115, "total": 260, "note": "3室2厅", "unitWan": 2.26, "discount": 8},
    {"name": "中海学仕里", "date": "2026-05-30", "area": 113, "total": 265, "note": "3室2厅", "unitWan": 2.34, "discount": 4},
    {"name": "中海学仕里", "date": "2026-05-07", "area": 130, "total": 292, "note": "3室2厅", "unitWan": 2.24, "discount": 26},
    {"name": "中海学仕里", "date": "2026-05-07", "area": 113, "total": 275, "note": "3室2厅", "unitWan": 2.43, "discount": 10},
    {"name": "中海学仕里", "date": "2026-05-02", "area": 130, "total": 290, "note": "3室2厅", "unitWan": 2.22, "discount": 25},
    {"name": "中海学仕里", "date": "2026-04-23", "area": 112, "total": 266, "note": "3室2厅", "unitWan": 2.37, "discount": 13.9},
    {"name": "中海学仕里", "date": "2026-04-05", "area": 113, "total": 268, "note": "3室1厅", "unitWan": 2.37, "discount": 16.5},
    {"name": "中海学仕里", "date": "2026-03-28", "area": 113, "total": 266, "note": "3室2厅", "unitWan": 2.35, "discount": 3.3},
    {"name": "中海学仕里", "date": "2026-03-23", "area": 143, "total": 308, "note": "4室2厅", "unitWan": 2.15, "discount": 49.5},
    {"name": "中海学仕里", "date": "2026-03-19", "area": 143, "total": 380, "note": "4室2厅", "unitWan": 2.65, "discount": 32},
    {"name": "中海学仕里", "date": "2026-03-13", "area": 112, "total": 249, "note": "3室2厅", "unitWan": 2.22, "discount": 15.5},
    {"name": "中海学仕里", "date": "2026-03-12", "area": 112, "total": 270, "note": "3室1厅", "unitWan": 2.41, "discount": 21.4},
    {"name": "中海学仕里", "date": "2026-03-06", "area": 130, "total": 294, "note": "3室2厅", "unitWan": 2.25, "discount": 20.8},
    {"name": "中海学仕里", "date": "2026-02-06", "area": 113, "total": 261, "note": "3室2厅", "unitWan": 2.31, "discount": 38.7},
    {"name": "中海学仕里", "date": "2026-01-27", "area": 114, "total": 265, "note": "3室2厅", "unitWan": 2.31, "discount": 25},
    {"name": "中海学仕里", "date": "2026-01-24", "area": 130, "total": 300, "note": "3室2厅", "unitWan": 2.3, "discount": 20},
    {"name": "中海学仕里", "date": "2026-01-23", "area": 130, "total": 295, "note": "3室2厅", "unitWan": 2.26, "discount": 20},
    {"name": "中海学仕里", "date": "2026-01-18", "area": 113, "total": 261, "note": "3室2厅", "unitWan": 2.3, "discount": 18},
    {"name": "中海学仕里", "date": "2026-01-12", "area": 113, "total": 262, "note": "3室1厅", "unitWan": 2.31, "discount": 18},
    {"name": "中海学仕里", "date": "2026-01-04", "area": 113, "total": 266, "note": "3室2厅", "unitWan": 2.35, "discount": 12},
    {"name": "中海学仕里", "date": "2025-12-07", "area": 115, "total": 264, "note": "3室1厅", "unitWan": 2.3, "discount": 19.5},
    {"name": "中海学仕里", "date": "2025-12-06", "area": 112, "total": 282, "note": "3室2厅", "unitWan": 2.51, "discount": 13},
    {"name": "中海学仕里", "date": "2025-11-17", "area": 115, "total": 268, "note": "3室2厅", "unitWan": 2.33, "discount": 15},
    {"name": "中海学仕里", "date": "2025-11-13", "area": 114, "total": 286, "note": "3室2厅", "unitWan": 2.5, "discount": 24},
    {"name": "中海学仕里", "date": "2025-11-01", "area": 113, "total": 269, "note": "3室1厅", "unitWan": 2.38, "discount": 18.3},
    {"name": "中海学仕里", "date": "2025-10-21", "area": 113, "total": 270, "note": "3室1厅", "unitWan": 2.38, "discount": 13.8},
    {"name": "中海学仕里", "date": "2025-10-14", "area": 114, "total": 292, "note": "3室2厅", "unitWan": 2.55, "discount": 17},
    {"name": "中海学仕里", "date": "2025-10-11", "area": 112, "total": 285, "note": "3室2厅", "unitWan": 2.54, "discount": 4.8},
    {"name": "中海学仕里", "date": "2025-09-22", "area": 143, "total": 370, "note": "4室1厅", "unitWan": 2.58, "discount": 21},
    {"name": "中海学仕里", "date": "2025-09-04", "area": 112, "total": 283, "note": "3室1厅", "unitWan": 2.52, "discount": 11.8},
    {"name": "中海学仕里", "date": "2025-08-31", "area": 112, "total": 279, "note": "3室2厅", "unitWan": 2.48, "discount": 10},
    {"name": "中海学仕里", "date": "2025-07-21", "area": 113, "total": 283, "note": "3室2厅", "unitWan": 2.51, "discount": 6.1},
    {"name": "中海学仕里", "date": "2025-07-04", "area": 113, "total": 282, "note": "3室1厅", "unitWan": 2.49, "discount": 9},
    {"name": "中海学仕里", "date": "2025-06-15", "area": 115, "total": 278, "note": "3室2厅", "unitWan": 2.42, "discount": 10.2},
    {"name": "中海学仕里", "date": "2025-06-08", "area": 113, "total": 285, "note": "3室2厅", "unitWan": 2.52, "discount": 7.5},
    {"name": "中海学仕里", "date": "2025-06-07", "area": 113, "total": 288, "note": "3室2厅", "unitWan": 2.54, "discount": 11},
    {"name": "中海学仕里", "date": "2025-06-02", "area": 115, "total": 288, "note": "3室2厅", "unitWan": 2.51, "discount": 20.7},
    {"name": "中海学仕里", "date": "2025-05-24", "area": 112, "total": 289, "note": "3室2厅", "unitWan": 2.58, "discount": 9.2},
    {"name": "中海学仕里", "date": "2025-05-21", "area": 113, "total": 287, "note": "3室2厅", "unitWan": 2.53, "discount": 8},
    {"name": "中海学仕里", "date": "2025-05-20", "area": 114, "total": 304, "note": "3室1厅", "unitWan": 2.66, "discount": 15.3},
    {"name": "中海学仕里", "date": "2025-05-20", "area": 113, "total": 293, "note": "3室2厅", "unitWan": 2.59, "discount": 7},
    {"name": "中海学仕里", "date": "2025-05-17", "area": 168, "total": 503, "note": "4室2厅", "unitWan": 2.98, "discount": 16},
    {"name": "中海学仕里", "date": "2025-04-27", "area": 113, "total": 290, "note": "3室2厅", "unitWan": 2.56, "discount": 7},
    {"name": "中海学仕里", "date": "2025-04-25", "area": 114, "total": 294, "note": "3室1厅", "unitWan": 2.57, "discount": 4.3},
    {"name": "中海学仕里", "date": "2025-04-07", "area": 113, "total": 294, "note": "3室2厅", "unitWan": 2.59, "discount": 5},
    {"name": "中海学仕里", "date": "2025-04-03", "area": 113, "total": 287, "note": "3室2厅", "unitWan": 2.53, "discount": 11},
    {"name": "中海学仕里", "date": "2025-04-02", "area": 129, "total": 348, "note": "3室2厅", "unitWan": 2.69, "discount": 16},
    {"name": "中海学仕里", "date": "2025-03-29", "area": 115, "total": 291, "note": "3室2厅", "unitWan": 2.53, "discount": 4},
    {"name": "中海学仕里", "date": "2025-03-27", "area": 112, "total": 278, "note": "3室2厅", "unitWan": 2.47, "discount": 16.7},
    {"name": "中海学仕里", "date": "2025-03-22", "area": 113, "total": 296, "note": "3室2厅", "unitWan": 2.61, "discount": 13},
    {"name": "中海学仕里", "date": "2025-03-20", "area": 114, "total": 300, "note": "3室2厅", "unitWan": 2.62, "discount": 11},
    {"name": "中海学仕里", "date": "2025-03-19", "area": 115, "total": 291, "note": "3室2厅", "unitWan": 2.53, "discount": 12.5},
    {"name": "中海学仕里", "date": "2025-03-15", "area": 114, "total": 306, "note": "3室2厅", "unitWan": 2.67, "discount": 22},
    {"name": "中海学仕里", "date": "2025-03-01", "area": 113, "total": 298, "note": "3室2厅", "unitWan": 2.63, "discount": 7},
    {"name": "中海学仕里", "date": "2025-02-16", "area": 114, "total": 300, "note": "3室2厅", "unitWan": 2.62, "discount": 20},
    {"name": "保利天汇", "date": "2026-11-02", "area": 129, "total": 202, "note": "3室2厅", "unitWan": 1.57, "discount": 58},
    {"name": "保利天汇", "date": "2026-10-18", "area": 129, "total": 208, "note": "3室2厅", "unitWan": 1.62, "discount": 27.5},
    {"name": "保利天汇", "date": "2026-10-17", "area": 142, "total": 220, "note": "3室1厅", "unitWan": 1.55, "discount": 59.7},
    {"name": "保利天汇", "date": "2026-10-04", "area": 129, "total": 204, "note": "3室2厅", "unitWan": 1.58, "discount": 10.6},
    {"name": "保利天汇", "date": "2026-09-13", "area": 129, "total": 204, "note": "3室2厅", "unitWan": 1.58, "discount": 15.4},
    {"name": "保利天汇", "date": "2026-09-12", "area": 129, "total": 204, "note": "3室2厅", "unitWan": 1.58, "discount": 11},
    {"name": "保利天汇", "date": "2026-08-15", "area": 141, "total": 211, "note": "3室2厅", "unitWan": 1.49, "discount": 37},
    {"name": "保利天汇", "date": "2026-08-10", "area": 143, "total": 210, "note": "4室2厅", "unitWan": 1.46, "discount": 28},
    {"name": "保利天汇", "date": "2026-07-29", "area": 129, "total": 202, "note": "3室2厅", "unitWan": 1.57, "discount": 17.2},
    {"name": "保利天汇", "date": "2026-07-26", "area": 127, "total": 194, "note": "3室2厅", "unitWan": 1.52, "discount": 21},
    {"name": "保利天汇", "date": "2026-07-18", "area": 143, "total": 219, "note": "4室2厅", "unitWan": 1.53, "discount": 23.5},
    {"name": "保利天汇", "date": "2026-06-14", "area": 128, "total": 201, "note": "3室2厅", "unitWan": 1.57, "discount": 18.5},
    {"name": "保利天汇", "date": "2026-04-20", "area": 140, "total": 229, "note": "3室2厅", "unitWan": 1.64, "discount": 26},
    {"name": "保利天汇", "date": "2026-04-19", "area": 139, "total": 223, "note": "3室2厅", "unitWan": 1.6, "discount": 21.2},
    {"name": "保利天汇", "date": "2026-04-14", "area": 140, "total": 219, "note": "3室2厅", "unitWan": 1.56, "discount": 16},
    {"name": "保利天汇", "date": "2026-04-07", "area": 141, "total": 225, "note": "3室2厅", "unitWan": 1.59, "discount": 18},
    {"name": "保利天汇", "date": "2026-04-06", "area": 127, "total": 210, "note": "3室2厅", "unitWan": 1.64, "discount": 35},
    {"name": "保利天汇", "date": "2026-04-03", "area": 141, "total": 223, "note": "3室2厅", "unitWan": 1.58, "discount": 18.2},
    {"name": "保利天汇", "date": "2026-03-24", "area": 143, "total": 214, "note": "3室2厅", "unitWan": 1.5, "discount": 23.5},
    {"name": "保利天汇", "date": "2026-03-24", "area": 129, "total": 203, "note": "3室2厅", "unitWan": 1.57, "discount": 22},
    {"name": "保利天汇", "date": "2025-11-29", "area": 143, "total": 244, "note": "3室2厅", "unitWan": 1.7, "discount": 31},
    {"name": "保利天汇", "date": "2025-11-23", "area": 128, "total": 227, "note": "3室1厅", "unitWan": 1.77, "discount": 17.4},
    {"name": "保利天汇", "date": "2025-10-07", "area": 141, "total": 255, "note": "3室2厅", "unitWan": 1.8, "discount": 15},
    {"name": "保利天汇", "date": "2025-09-17", "area": 143, "total": 231, "note": "4室2厅", "unitWan": 1.61, "discount": 29},
    {"name": "保利天汇", "date": "2025-08-31", "area": 128, "total": 241, "note": "3室2厅", "unitWan": 1.88, "discount": 27},
    {"name": "保利天汇", "date": "2025-07-27", "area": 143, "total": 267, "note": "4室2厅", "unitWan": 1.86, "discount": 38},
    {"name": "保利云谷天汇", "date": "2026-10-29", "area": 125, "total": 228, "note": "3室2厅", "unitWan": 1.82, "discount": 62},
    {"name": "保利云谷天汇", "date": "2026-10-05", "area": 142, "total": 249, "note": "4室2厅", "unitWan": 1.74, "discount": 13},
    {"name": "保利云谷天汇", "date": "2026-09-12", "area": 125, "total": 225, "note": "3室2厅", "unitWan": 1.8, "discount": 19.5},
    {"name": "保利云谷天汇", "date": "2026-08-16", "area": 125, "total": 225, "note": "3室2厅", "unitWan": 1.79, "discount": 15},
    {"name": "保利云谷天汇", "date": "2026-08-01", "area": 142, "total": 250, "note": "4室2厅", "unitWan": 1.75, "discount": 29.5},
    {"name": "保利云谷天汇", "date": "2026-07-30", "area": 125, "total": 206, "note": "3室2厅", "unitWan": 1.64, "discount": 29},
    {"name": "保利云谷天汇", "date": "2026-07-26", "area": 142, "total": 250, "note": "4室2厅", "unitWan": 1.76, "discount": 42.5},
    {"name": "保利云谷天汇", "date": "2026-07-10", "area": 142, "total": 270, "note": "4室2厅", "unitWan": 1.89, "discount": 19},
    {"name": "保利云谷天汇", "date": "2026-06-19", "area": 124, "total": 216, "note": "3室2厅", "unitWan": 1.73, "discount": 24},
    {"name": "保利云谷天汇", "date": "2026-05-05", "area": 143, "total": 288, "note": "4室2厅", "unitWan": 2.01, "discount": 30.5},
    {"name": "保利云谷天汇", "date": "2026-04-11", "area": 125, "total": 233, "note": "3室2厅", "unitWan": 1.86, "discount": 15.7},
    {"name": "中国铁建西派樘樾", "date": "2025-09-16", "area": 222, "total": 480, "note": "4室2厅", "unitWan": 2.16, "discount": 30},
    {"name": "中国铁建西派樘樾", "date": "2025-07-13", "area": 189, "total": 340, "note": "4室2厅", "unitWan": 1.79, "discount": 55.5},
    {"name": "中国铁建西派樘樾", "date": "2025-07-04", "area": 190, "total": 359, "note": "4室2厅", "unitWan": 1.89, "discount": 56},
    {"name": "中国铁建西派樘樾", "date": "2025-03-16", "area": 171, "total": 361, "note": "4室2厅", "unitWan": 2.1, "discount": 34},
    # 软西 2026-12 月度成交档案（截图无具体成交日，统一记月末 2026-12-31；单价为精确元/㎡）
    {"name": "苏宁云著", "date": "2026-12-31", "area": 108, "total": 172, "note": "", "unitYuan": 15917, "source": "软西成交档案"},
    {"name": "苏宁云著", "date": "2026-12-31", "area": 108, "total": 173.6, "note": "", "unitYuan": 16074, "source": "软西成交档案"},
    {"name": "苏宁云著", "date": "2026-12-31", "area": 129, "total": 190, "note": "", "unitYuan": 14721, "source": "软西成交档案"},
    {"name": "云水天境", "date": "2026-12-31", "area": 139, "total": 214, "note": "", "unitYuan": 15342, "source": "软西成交档案"},
    {"name": "云水天境", "date": "2026-12-31", "area": 143, "total": 220.2, "note": "", "unitYuan": 15361, "source": "软西成交档案"},
    {"name": "云水天境", "date": "2026-12-31", "area": 143, "total": 220.8, "note": "", "unitYuan": 15402, "source": "软西成交档案"},
    {"name": "天谷时代", "date": "2026-12-31", "area": 118, "total": 223.8, "note": "", "unitYuan": 18956, "source": "软西成交档案"},
    {"name": "天谷时代", "date": "2026-12-31", "area": 118, "total": 211.5, "note": "", "unitYuan": 18013, "source": "软西成交档案"},
    {"name": "保利云谷天汇", "date": "2026-12-31", "area": 125, "total": 213, "note": "", "unitYuan": 17040, "source": "软西成交档案"},
    {"name": "保利云谷天汇", "date": "2026-12-31", "area": 125, "total": 218, "note": "", "unitYuan": 17360, "source": "软西成交档案"},
    {"name": "山海境", "date": "2026-12-31", "area": 133, "total": 192, "note": "", "unitYuan": 14366, "source": "软西成交档案"},
    {"name": "山海境", "date": "2026-12-31", "area": 110, "total": 171, "note": "", "unitYuan": 15430, "source": "软西成交档案"},
    {"name": "保利天汇", "date": "2026-12-31", "area": 142, "total": 206, "note": "", "unitYuan": 14496, "source": "软西成交档案"},
)


RAW_COMMUNITY_RENTALS: tuple[dict, ...] = (
    # 中海天谷时代 2026-12 租赁成交（截图无具体成交日，统一记月末 2026-12-31）
    {
        "name": "中海天谷时代",
        "date": "2026-12-31",
        "listingId": "101141114132",
        "area": 133,
        "listRent": 4200,
        "dealRent": 3600,
        "layout": "3室2厅1厨2卫",
        "floor": "中/26",
        "orientation": "南/北",
        "source": "链家/贝壳租赁",
    },
    {
        "name": "中海天谷时代",
        "date": "2026-12-31",
        "listingId": "101141125484",
        "area": 133.84,
        "listRent": 3800,
        "dealRent": 3800,
        "layout": "3室2厅1厨2卫",
        "floor": "中/22",
        "orientation": "南/北",
        "source": "链家/贝壳租赁",
    },
    {
        "name": "中海天谷时代",
        "date": "2026-12-31",
        "listingId": "101138705312",
        "area": 118,
        "listRent": 3200,
        "dealRent": 2800,
        "layout": "2室2厅1厨2卫",
        "floor": "低/26",
        "orientation": "南",
        "source": "链家/贝壳租赁",
    },
    {
        "name": "中海天谷时代",
        "date": "2026-12-31",
        "listingId": "101140453258",
        "area": 128,
        "listRent": 2950,
        "dealRent": 2700,
        "layout": "3室2厅1厨1卫",
        "floor": "高/17",
        "orientation": "南",
        "source": "链家/贝壳租赁",
    },
)


def load_seed_community_deals() -> list[CommunityDealRow]:
    """返回经过类型转换的 148 条小区二手房成交记录。"""
    rows: list[CommunityDealRow] = []
    for item in RAW_COMMUNITY_DEALS:
        dt_str = str(item["date"])
        has_exact_unit = "unitYuan" in item
        unit_price_yuan = (
            int(item["unitYuan"])
            if has_exact_unit
            else round(float(item["unitWan"]) * 10000)
        )
        rows.append(
            CommunityDealRow(
                deal_date=date.fromisoformat(dt_str),
                ym=dt_str[:7],
                community_name=str(item["name"]),
                area_sqm=float(item["area"]),
                total_price_wan=float(item["total"]),
                unit_price_yuan=unit_price_yuan,
                unit_price_approx=not has_exact_unit,
                layout=str(item.get("note") or ""),
                source=str(item.get("source") or "西安房小团"),
            )
        )
    return rows


def load_seed_community_rentals() -> list[CommunityRentalRow]:
    """返回经过类型转换的小区租赁成交记录。"""
    rows: list[CommunityRentalRow] = []
    for item in RAW_COMMUNITY_RENTALS:
        dt_str = str(item["date"])
        list_rent = item.get("listRent")
        rows.append(
            CommunityRentalRow(
                deal_date=date.fromisoformat(dt_str),
                ym=dt_str[:7],
                community_name=str(item["name"]),
                listing_id=str(item.get("listingId") or ""),
                area_sqm=float(item["area"]),
                list_rent_yuan=int(list_rent) if list_rent is not None else None,
                deal_rent_yuan=int(item["dealRent"]),
                layout=str(item.get("layout") or ""),
                floor_info=str(item.get("floor") or ""),
                orientation=str(item.get("orientation") or ""),
                source=str(item.get("source") or "链家/贝壳租赁"),
            )
        )
    return rows
