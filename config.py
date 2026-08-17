"""
BTC 三层共振信号库 - 配置文件
================================
集中管理：指标定义、进度归一化规则、Notion 页面 ID 映射。
调整阈值或新增指标只改这里，不动主脚本逻辑。

进度口径统一定义为「距顶部进度 0-100」（与 CoinGlass 一致）：
  - 进度 = 当前值相对「中性下沿 → 顶部阈值」区间的百分比位置
  - 100 = 已达顶部阈值（极热/逃顶）
  -   0 = 在中性下沿或更冷（极冷/抄底侧）
  - 反向指标（值越低越接近顶）由各自的 progress 函数内部处理方向

档位映射（在 Notion 公式列里完成，这里只写回「当前进度」数字）：
  >=80 -> +2 | 60-80 -> +1 | 40-60 -> 0 | 20-40 -> -1 | <20 -> -2
见下方 TIER_BOUNDS —— 「信号状态」的分界由它推导，不再各写一份魔法数字。
"""

# ============================================================
# Notion 数据源（collection）ID —— 写回时定位每一行
# ============================================================
NOTION_DATA_SOURCE_ID = "707e82bf-b2a4-4a8d-820c-3bae92fe9f0b"

# Notion 数据库 page_id（用于查询所有行）
NOTION_DATABASE_ID = "d369670c-92d4-4046-b0c0-bcd9c2892c44"

# Notion API 版本
NOTION_VERSION = "2022-06-28"


# ============================================================
# 进度归一化辅助函数
# ============================================================
def clamp(x, lo=0.0, hi=100.0):
    """把进度限制在 0-100 之间"""
    return max(lo, min(hi, x))


def progress_up(value, neutral_low, top_threshold):
    """
    正向指标：值越高越接近顶部。
    例：MVRV Z-score，neutral_low=0，top=7 -> 当前0.37 约等于 5%
    """
    if value is None:
        return None
    span = top_threshold - neutral_low
    if span == 0:
        return None
    return clamp((value - neutral_low) / span * 100.0)


def progress_down(value, neutral_high, top_threshold):
    """
    反向指标：值越低越接近顶部。
    例：ETF占比参考<=3.5%，当前11.28% -> 离顶还远，进度低
    neutral_high 是「最冷」侧的高值，top_threshold 是顶部（低值）
    """
    if value is None:
        return None
    span = neutral_high - top_threshold
    if span == 0:
        return None
    return clamp((neutral_high - value) / span * 100.0)


# ============================================================
# 指标注册表
# ============================================================
# 每个指标：
#   key        : 内部标识
#   notion_name: Notion 中「指标」标题（用于匹配行）
#   source     : 采集器函数名（见 fetch_signals.py 的 FETCHERS）
#   progress   : (fn, *args) 进度计算；fn 接收采集到的原始值 value
#   enabled    : 是否纳入自动化（False = 留手填）
#
# 注意：链上估值类（MVRV/NUPL/SOPR/Puell/RHODL）在路线A下无免费权威源，
#       标 enabled=False，保持手填，待路线B/C再开启。

INDICATORS = [
    # ---------- ① 价格趋势 ----------
    {
        "key": "mayer", "weight": "中",
        "notion_name": "Mayer Multiple",
        "source": "mayer_multiple",
        "progress": ("progress_up", 0.8, 2.4),   # 中性下沿0.8，顶部2.4
        "enabled": True,
    },
    {
        "key": "pi_cycle", "weight": "中",
        "notion_name": "Pi Cycle Top",
        "source": "pi_cycle",
        "progress": ("progress_up", 0.0, 1.0),    # 比值 111DMA/(2*350DMA)，>=1 触顶
        "enabled": True,
    },
    {
        "key": "ma200w", "weight": "中",
        "notion_name": "200周均线偏离",
        "source": "ma200w_mult",
        "progress": ("progress_up", 1.0, 5.0),     # 价格/200周线，参考彩虹顶约5x
        "enabled": True,
    },

    # ---------- ② 链上估值（BGeometrics 官方直出）----------
    # 曾尝试改用 Coin Metrics 社区版自算以省配额，实测 runner 上
    # CapMrktCurUSD/CapRealUSD 返回 403、IssuanceUSD 返回 400（社区版已不开放
    # 这些字段，fetch_signals.py 里「已验证社区版可用」的注释是过时的），故退回 BG。
    # 恐惧贪婪与 Funding Rate 已迁到免费无限额的源，BG 用量 6 -> 4，配额够用。
    {"key": "mvrv", "weight": "高", "notion_name": "MVRV Z-score", "source": "bg_mvrv_zscore",
     "progress": ("progress_up", 0.0, 7.0), "enabled": True},
    {"key": "nupl", "weight": "高", "notion_name": "NUPL 净未实现盈亏", "source": "bg_nupl",
     "progress": ("progress_up", 0.0, 0.75), "enabled": True},
    {"key": "puell", "weight": "中", "notion_name": "Puell Multiple", "source": "bg_puell",
     "progress": ("progress_up", 0.5, 4.0), "enabled": True},
    # SOPR：BGeometrics 官方直出，自算不可行的问题已解决
    # 进度区间 0.97(熊底投降)→1.04(牛顶获利了结)，当前1.001约46%(中性)
    {"key": "sopr", "weight": "中", "notion_name": "SOPR", "source": "bg_sopr",
     "progress": ("progress_up", 0.97, 1.04), "enabled": True},
    # LTH-SOPR：长期持有者(>155天)卖出时的盈亏比，取7日中位数——
    # 原始序列有 29.3、24.5 这类极端值(老币大额移动)，单日读数无意义。
    # 低于1 = 老手亏损割肉。2022年11月大底前90天中位数 0.574，牛市常在 1.5-3.0。
    # 权重给「高」而非按供应占比推算：LTH 虽占75%供应但极少卖出，
    # 一旦跌破1，信息量远大于常年贴着1波动的 STH-SOPR。
    {"key": "lth_sopr", "weight": "高", "notion_name": "LTH-SOPR 长期持有者盈亏",
     "source": "bg_lth_sopr", "progress": ("progress_up", 0.55, 2.5), "enabled": True},
    # 投降持续度：过去90天中 LTH-SOPR<1 的天数占比。量化「投降持续了多久」
    # 而非「今天亏没亏」，自动过滤单日噪声。反向指标：占比越高越冷。
    # 参考：2022年11月见底前90天为 92.2%，牛市期间接近 0%。
    {"key": "lth_capitulation", "weight": "高", "notion_name": "投降持续度",
     "source": "bg_lth_capitulation", "progress": ("progress_down", 92.0, 0.0), "enabled": True},

    # ---------- ③ 资金流动性 ----------
    {
        "key": "ffr", "weight": "高",
        "notion_name": "联邦基金利率 FFR",
        "source": "fred_ffr",
        # FFR 是宏观锚，方向特殊：加息(高)=利空(偏顶/热)，降息(低)=利多(偏冷/底)
        # 用 progress_up：利率越高越"热"。中性约2%，顶部约5.5%
        "progress": ("progress_up", 2.0, 5.5),
        "enabled": True,
    },
    {
        "key": "real_rate_10y", "weight": "高",
        "notion_name": "美国实际利率 10Y",
        "source": "fred_real_rate_10y",
        # 实际利率越高＝真实资金成本越贵＝对 BTC 越不利（偏顶/偏热端），故 progress_up。
        # 区间按利率超级周期的跨度取 -1.0 ~ 5.0（1950-81 升、1981-2020 降、2022-23 反转）。
        # 注意：DFII10 是实际利率（TIPS，已扣通胀），历史区间约 -1.2% ~ 2.5%，
        # 比名义收益率窄得多。用 5.0 作上限意味着本指标实际上够不到 80% 的逃顶档，
        # 属于有意为之的保守设定。若想让它能触顶，要么把上限收到 2.5 附近，
        # 要么改用名义收益率（FRED 系列 DGS10）——那时 5.0 才名副其实。
        "progress": ("progress_up", -1.0, 5.0),
        "enabled": True,
    },
    {
        "key": "fear_greed", "weight": "中",
        "notion_name": "恐惧贪婪指数",
        # Alternative.me 免费无限额，回到设计文档的原始选择
        "source": "fear_greed",
        "progress": ("progress_up", 20.0, 80.0),   # 20恐惧 80贪婪
        "enabled": True,
    },
    {
        "key": "stablecoin", "weight": "中",
        "notion_name": "稳定币供应",
        "source": "stablecoin_mcap",
        # 返回值=当前供应相对90日均值的偏离%（双向）
        # 映射：-8%(大幅收缩/偏冷) → 0；0%(持平) → 50；+8%(大幅扩张/资金涌入) → 100
        "progress": ("progress_up", -8.0, 8.0),
        "enabled": True,
    },
    {
        "key": "funding", "weight": "中",
        "notion_name": "Funding Rate",
        # OKX 公开端点，无配额压力，回到设计文档的原始选择
        "source": "funding_rate",
        "progress": ("progress_up", 0.0, 0.1),     # 当前费率%，>=0.1%过热
        "enabled": True,
    },
    {
        "key": "coinbase_premium", "weight": "低",
        "notion_name": "Coinbase Premium",
        "source": "coinbase_premium",
        # 溢价是双向情绪，归一化较弱；先关，避免误导
        "progress": ("progress_up", 0.0, 0.5),
        "enabled": False,
    },
    {
        "key": "etf_flow", "weight": "低",
        "notion_name": "ETF 净流",
        "source": None,        # SoSoValue 无稳定公开API，路线A手填
        "progress": ("progress_up", 0.0, 1.0),
        "enabled": False,
    },
]

# 进度函数名 -> 实际函数 的解析表
PROGRESS_FUNCS = {
    "progress_up": progress_up,
    "progress_down": progress_down,
}


# ============================================================
# 档位边界 —— 全项目唯一定义处
# ============================================================
# 进度落在哪一段，就是哪一档：
#   >=80 -> +2 | 60-80 -> +1 | 40-60 -> 0 | 20-40 -> -1 | <20 -> -2
TIER_BOUNDS = (80.0, 60.0, 40.0, 20.0)

# 「信号状态」是档位的粗粒度归并，三个状态各自是若干完整档位的并集：
#   逃顶 = {+2, +1}（进度 >= 60）  中性 = {0}（40-60）  抄底 = {-1, -2}（< 40）
# 因此分界直接取自 TIER_BOUNDS，不另写数字——改档位边界时两者自动同步。
SIGNAL_TOP = TIER_BOUNDS[1]      # 60：>= 此值判逃顶
SIGNAL_BOTTOM = TIER_BOUNDS[2]   # 40：<  此值判抄底

# 注意：Notion 的「档位得分」「加权得分」两个公式列各自内联了一份同样的
#      80/60/40/20（Notion 公式列之间不能互相引用，只能复制），无法从这里同步。
#      改动 TIER_BOUNDS 时，那两个公式也要一起改，否则看板与脚本会对不上。


def signal_status(progress):
    """
    当前进度 -> Notion「信号状态」的选项名。
    progress 为 None 时返回 None，调用方据此跳过该字段，
    避免采集失败把已有状态抹掉。
    返回值必须与 Notion select 列的选项逐字一致（含 emoji），否则写回被拒。
    """
    if progress is None:
        return None
    if progress >= SIGNAL_TOP:
        return "🔴逃顶"
    if progress >= SIGNAL_BOTTOM:
        return "⚪中性"
    return "🟢抄底"
