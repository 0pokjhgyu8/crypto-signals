"""
每日快照 - 把当天所有指标读数追加成一行，存进独立的快照数据库
=============================================================
信号库是「当前状态」，每天覆盖写；本模块是「历史流水」，每天追加一行。
两者互补：前者回答"现在冷不冷"，后者回答"什么时候开始冷的、冷了多久"。

只在 main.py 采集循环跑完后调一次，失败不影响主流程（快照是增值功能，
不能因为它挂了就让整个 Action 变红）。
"""

import os
import datetime
import requests

NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

# 快照库的 data_source id，存 GitHub Secret；没配就静默跳过，不报错
SNAPSHOT_DS = os.environ.get("NOTION_SNAPSHOT_DS", "")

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


def _headers():
    return {
        "Authorization": f"Bearer {os.environ.get('NOTION_TOKEN', '')}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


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


def write_snapshot(collected, btc_price=None):
    """
    collected: {config_key: (value, progress, weight_str)}
               weight_str 是 config 里的权重（"高"/"中"/"低"），
               用于算加权得分；取不到就按"中"处理。
    btc_price: 当天 BTC 价格，可选。

    返回 (成功?, 说明)。任何异常都吞掉转成 False，不让主流程崩。
    """
    if not SNAPSHOT_DS:
        return False, "未配置 NOTION_SNAPSHOT_DS，跳过快照"
    if not collected:
        return False, "无数据可写"

    today = datetime.date.today().isoformat()
    props = {
        "日期": {"title": [{"text": {"content": today}}]},
        "记录日": {"date": {"start": today}},
    }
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
        r = requests.post(
            f"{NOTION_API}/pages",
            headers=_headers(),
            json={
                "parent": {"type": "data_source_id", "data_source_id": SNAPSHOT_DS},
                "properties": props,
            },
            timeout=20,
        )
        if r.status_code == 200:
            return True, f"总分 {total}/±{max_abs}"
        return False, f"HTTP {r.status_code}: {r.text[:200]}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
