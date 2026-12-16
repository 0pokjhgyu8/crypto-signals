"""
每日快照 - 把当天所有指标读数追加成一行，存进独立的快照数据库
=============================================================
信号库是「当前状态」，每天覆盖写；本模块是「历史流水」，每天追加一行。
两者互补：前者回答"现在冷不冷"，后者回答"什么时候开始冷的、冷了多久"。

只在 main.py 采集循环跑完后调一次；未新增快照会在主流程报告失败。
"""

import os
import hashlib
import uuid
import datetime
from zoneinfo import ZoneInfo
import requests

NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"

# 可选快照 data source 配置：缺失时按快照库名检索并校验固定 ID；错误配置绝不回退。
SNAPSHOT_DS = os.environ.get("NOTION_SNAPSHOT_DS", "")
SNAPSHOT_DATABASE = ""

# config 的 key -> 快照库的列名。没列在这里的指标不进快照。
KEY_TO_COL = {
    "mayer": "Mayer",
    "pi_cycle": "PiCycle",
    "ma200w": "MA200W比值",
    "mvrv": "MVRV_Z",
    "nupl": "NUPL",
    "sopr": "SOPR",
    "lth_sopr": "LTH_SOPR",
    "lth_capitulation": "投降持续度",
    "puell": "Puell",
    "ffr": "FFR",
    "real_rate_10y": "实际利率10Y",
    "fear_greed": "恐惧贪婪",
    "stablecoin": "稳定币偏离",
    "funding": "FundingRate",
    "etf_flow": "ETF净流",
}

# 层级归属，用于分层小计。与信号库的三层结构保持一致。
LAYER_OF = {
    "mayer": "price", "pi_cycle": "price", "ma200w": "price",
    "mvrv": "chain", "nupl": "chain", "sopr": "chain", "puell": "chain",
    "lth_sopr": "chain", "lth_capitulation": "chain",
    "ffr": "fund", "real_rate_10y": "fund", "fear_greed": "fund",
    "stablecoin": "fund", "funding": "fund", "etf_flow": "fund",
}

WEIGHT_NUM = {"高": 3, "中": 2, "低": 1}


def target_is_expected(target=None):
    # 仅允许写入现有正式快照库，不在公开代码中新增明文 Notion ID。
    try:
        normalized = str(uuid.UUID(SNAPSHOT_DS if target is None else target))
    except (ValueError, AttributeError):
        return False
    return hashlib.sha256(normalized.encode()).hexdigest() == "d3a760fa7fdf55e0347dfdc54b05d912b72c2273ffb4cc65d28e8c99cb50f110"



def database_is_expected(target):
    try:
        normalized = str(uuid.UUID(target))
    except (ValueError, AttributeError, TypeError):
        return False
    return hashlib.sha256(normalized.encode()).hexdigest() == "7e0359d6d3ddc4d6f457f804f105b55991ee407f233e347bc0134e7c4a373c53"


def _headers(version=NOTION_VERSION):
    return {
        "Authorization": f"Bearer {os.environ.get('NOTION_TOKEN', '')}",
        "Notion-Version": version,
        "Content-Type": "application/json",
    }


def resolve_snapshot_target():
    """Find only the pinned snapshot target; explicit bad config fails closed.

    Prefer current data source search. Older, single-source database connections
    may require legacy title search; accept only the pinned database ID in that case.
    """
    global SNAPSHOT_DS, SNAPSHOT_DATABASE
    if SNAPSHOT_DS:
        if not target_is_expected():
            return False, "NOTION_SNAPSHOT_DS 不是正式快照数据源"
        return True, "已配置，目标校验通过"

    for version, kind, match in (
        (NOTION_VERSION, "data_source", target_is_expected),
        ("2022-06-28", "database", database_is_expected),
    ):
        try:
            cursor = None
            matches = set()
            while True:
                payload = {
                    "query": "BTC 信号每日快照",
                    "filter": {"value": kind, "type": "object"},
                    "page_size": 100,
                }
                if cursor:
                    payload["start_cursor"] = cursor
                r = requests.post(f"{NOTION_API}/search", headers=_headers(version),
                                  json=payload, timeout=20)
                print(f"[snapshot discovery] {kind} search HTTP {r.status_code}")
                if r.status_code in (401, 403, 429):
                    return False, f"Notion 快照搜索 HTTP {r.status_code}"
                if r.status_code != 200:
                    matches.clear()
                    break
                result = r.json()
                for obj in result.get("results", []):
                    candidate = obj.get("id")
                    if obj.get("object") == kind and candidate and match(candidate):
                        matches.add(str(uuid.UUID(candidate)))
                if not result.get("has_more"):
                    break
                cursor = result.get("next_cursor")
                if not cursor:
                    return False, "Notion 搜索分页不完整"
            if len(matches) == 1:
                if kind == "data_source":
                    SNAPSHOT_DS = matches.pop()
                    return True, "现代 API 快照固定数据源校验通过"
                SNAPSHOT_DATABASE = matches.pop()
                return True, "旧版 API 快照固定数据库校验通过"
        except Exception as e:
            return False, f"读取快照目标失败: {type(e).__name__}"
    return False, "未找到正式快照目标；检查集成授权或配置 NOTION_SNAPSHOT_DS"


def _tier(progress):
    """进度 -> 档位得分。阈值与信号库的档位公式保持一致。"""
    if progress is None:
        return None
    if progress >= 80:
        return 2
    if progress >= 60:
        return 1
    if progress >= 40:
        return 0
    if progress >= 20:
        return -1
    return -2


def record_day():
    return datetime.datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def write_snapshot(collected, btc_price=None, note="", today=None):
    """
    collected: {config_key: (value, progress, weight_str)}
               weight_str 是 config 里的权重（"高"/"中"/"低"），
               用于算加权得分；取不到就按"中"处理。
    btc_price: 当天 BTC 价格，可选。

    返回 (成功?, 说明)。任何异常都吞掉转成 False，不让主流程崩。
    """
    if target_is_expected():
        version = NOTION_VERSION
        query_path = f"data_sources/{SNAPSHOT_DS}/query"
        parent = {"type": "data_source_id", "data_source_id": SNAPSHOT_DS}
    elif not SNAPSHOT_DS and database_is_expected(SNAPSHOT_DATABASE):
        version = "2022-06-28"
        query_path = f"databases/{SNAPSHOT_DATABASE}/query"
        parent = {"database_id": SNAPSHOT_DATABASE}
    else:
        return False, "快照目标未配置或不匹配正式快照库"
    if not collected:
        return False, "无数据可写"

    today = today or record_day()
    props = {
        "日期": {"title": [{"text": {"content": today}}]},
        "记录日": {"date": {"start": today}},
    }
    if note:
        props["备注"] = {"rich_text": [{"text": {"content": note[:1900]}}]}
    if btc_price is not None:
        props["BTC价格"] = {"number": round(float(btc_price), 2)}

    total = 0
    layer_sum = {"price": 0, "chain": 0, "fund": 0}
    max_abs = 0
    counts = {"cold": 0, "neutral": 0, "hot": 0}

    for key, (value, progress, weight) in collected.items():
        col = KEY_TO_COL.get(key)
        if col and value is not None:
            try:
                props[col] = {"number": round(float(value), 4)}
            except (TypeError, ValueError):
                pass

        tier = _tier(progress)
        if tier is None:
            continue

        w = WEIGHT_NUM.get(weight, 2)
        score = tier * w
        total += score
        max_abs += 2 * w
        layer = LAYER_OF.get(key)
        if layer:
            layer_sum[layer] += score

        if tier <= -1:
            counts["cold"] += 1
        elif tier >= 1:
            counts["hot"] += 1
        else:
            counts["neutral"] += 1

    props["加权总分"] = {"number": total}
    props["价格层小计"] = {"number": layer_sum["price"]}
    props["链上层小计"] = {"number": layer_sum["chain"]}
    props["资金层小计"] = {"number": layer_sum["fund"]}
    props["抄底数"] = {"number": counts["cold"]}
    props["中性数"] = {"number": counts["neutral"]}
    props["逃顶数"] = {"number": counts["hot"]}
    if max_abs:
        # 偏冷度：总分绝对值占理论极值的比例。总分为正时记为负数，
        # 这样一列就能同时表达方向和强度：负=偏冷，正=偏热。
        pct = round(abs(total) / max_abs * 100, 1)
        props["偏冷度"] = {"number": pct if total <= 0 else -pct}

    try:
        # 先核对当天是否已有记录；绝不覆盖旧快照或重复追加。
        q = requests.post(
            f"{NOTION_API}/{query_path}",
            headers=_headers(version),
            json={"filter": {"property": "记录日", "date": {"equals": today}}, "page_size": 1},
            timeout=20,
        )
        if q.status_code != 200:
            return False, f"快照查询 HTTP {q.status_code}"
        if q.json().get("results"):
            return False, "当天已存在快照，未覆盖或重复追加"
        r = requests.post(
            f"{NOTION_API}/pages",
            headers=_headers(version),
            json={
                "parent": parent,
                "properties": props,
            },
            timeout=20,
        )
        if r.status_code == 200:
            return True, f"日期 {today} | 指标 {len(collected)} | 总分 {total}/±{max_abs}"
        return False, f"HTTP {r.status_code}: {r.text[:200]}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"

