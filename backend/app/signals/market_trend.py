# backend/app/signals/market_trend.py
"""市场趋势判定（静态列表加权投票）——公用方法。

用户口径（2026-12-02）：
- 市场趋势不由单个币决定，而是由「信号扫描静态列表」signal_scan_static_symbols
  （默认 BTC/ETH/BNB）里各币的日线趋势**加权投票**得出；
- 权重按列表顺序：第一个 60%、第二个 20%、第三个 20%；如果配了更多币，
  最后的 20% 由第 3 个及之后的币均分（只有 2 个币时把权重归一化）；
- 同方向权重比率 ≥ 60% 的方向即为当前市场趋势，比率越高趋势越强；
- 任何方向的比率都达不到 60%（例如互相打架/大量 neutral）→ neutral（无趋势）。

各币的日线趋势复用 signals.trend_filter（三线 EMA，30 分钟缓存），
权重投票是纯本地计算，因此本方法调用开销极低；结果另有 60 秒整体缓存，
供「很多地方」高频调用（逆势开仓闸、日志文案、后续策略参考等）。

返回结构（永不含 None，异常降级为 neutral，绝不抛错）：
{
  'trend': 'long' | 'short' | 'neutral',
  'ratio': float,            # 当前趋势方向的权重比率（0~1），越高趋势越强
  'long_ratio': float,
  'short_ratio': float,
  'weights': {coin: float},  # 归一化后的实际权重
  'details': [{coin, trend, trend_label, weight}],
  'message': str,            # 人话文案（日志/前端共用）
  'empty': bool,             # 静态列表为空 = 无法判定
}
"""
import time
from typing import Any, Dict, List, Optional, Sequence

from loguru import logger

# 权重分配（用户 2026-12-02 定稿）：第一 60%、第二 20%、其余均分最后的 20%
WEIGHT_FIRST = 0.60
WEIGHT_SECOND = 0.20
WEIGHT_TAIL_TOTAL = 0.20
# 比率达到该值的方向即为当前市场趋势
TREND_THRESHOLD = 0.60

TREND_LABEL = {'long': '多头', 'short': '空头', 'neutral': '震荡'}

# symbol → (monotonic, result)；日线趋势本身在 TrendFilter 有 30min 缓存，
# 这里的整体缓存只是省掉投票与拼装的开销
_RESULT_CACHE: Dict[str, Any] = {}
_RESULT_TTL = 60.0


def compute_weights(coins: Sequence[str]) -> Dict[str, float]:
    """按静态列表顺序分配权重并归一化到总和 1。

    - 3 个及以上：0.6 / 0.2 / 剩余均分 0.2（总和恰好 1，无需归一化）
    - 2 个：0.6 / 0.2 → 归一化 0.75 / 0.25（首位仍占绝对主导）
    - 1 个：1.0（唯一币种即市场）
    """
    ordered: List[str] = []
    seen = set()
    for c in coins or []:
        coin = str(c or '').strip().upper()
        if coin and coin not in seen:
            seen.add(coin)
            ordered.append(coin)
    n = len(ordered)
    if n == 0:
        return {}
    if n == 1:
        return {ordered[0]: 1.0}
    raw = [WEIGHT_FIRST, WEIGHT_SECOND]
    if n > 2:
        raw += [WEIGHT_TAIL_TOTAL / (n - 2)] * (n - 2)
    total = sum(raw)
    return {coin: w / total for coin, w in zip(ordered, raw)}


def _trend_filter():
    """复用信号链路的日线趋势过滤器（延迟 import 避免循环依赖）。"""
    from .service import _get_trend_filter
    return _get_trend_filter()


async def get_market_trend(exchange: Any = None,
                           symbols: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """静态列表加权投票得出市场趋势。任何异常降级为 neutral，绝不抛错。

    :param exchange: ccxt 实例（用于把基础币种解析成完整交易对）；
                     不传时自动取共享实例，调用方无需关心资源管理
    :param symbols: 覆盖静态列表（测试/特殊场景用）；默认读 signal_scan_static_symbols
    """
    cached = _RESULT_CACHE.get('v')
    if cached and time.monotonic() - cached[0] < _RESULT_TTL:
        return cached[1]

    result = await _compute(exchange, symbols)
    _RESULT_CACHE['v'] = (time.monotonic(), result)
    return result


def invalidate_market_trend_cache() -> None:
    """静态列表变更后可调用（可选；TTL 只有 60s，不调也会很快过期）。"""
    _RESULT_CACHE.clear()


async def _compute(exchange: Any, symbols: Optional[Sequence[str]]) -> Dict[str, Any]:
    try:
        if symbols is None:
            from ..config.config import load_settings
            settings = load_settings() or {}
            symbols = settings.get('signal_scan_static_symbols') or []

        weights = compute_weights(symbols)
        if not weights:
            return _empty('静态列表为空，无法判定市场趋势')

        if exchange is None:
            from ..core.exchange_manager import get_shared_exchange
            exchange = await get_shared_exchange()

        from ..logic.utils import resolve_full_symbol

        details: List[Dict[str, Any]] = []
        trends: Dict[str, str] = {}
        for coin, weight in weights.items():
            full_symbol = resolve_full_symbol(exchange, coin)
            trend = 'neutral'
            if full_symbol:
                try:
                    trend = await _trend_filter().trend_of(full_symbol)
                except Exception as e:  # noqa: BLE001 - 单币失败不影响整体
                    logger.warning(f'📊 [市场趋势] {coin} 日线判定异常（按震荡处理）: {e}')
            trends[coin] = trend
            details.append({'coin': coin, 'trend': trend,
                            'trend_label': TREND_LABEL.get(trend, trend),
                            'weight': round(weight, 4)})

        total = sum(weights.values()) or 1.0
        long_ratio = sum(weights[c] for c, t in trends.items() if t == 'long') / total
        short_ratio = sum(weights[c] for c, t in trends.items() if t == 'short') / total
        if long_ratio >= TREND_THRESHOLD and long_ratio >= short_ratio:
            trend, ratio = 'long', long_ratio
        elif short_ratio >= TREND_THRESHOLD and short_ratio > long_ratio:
            trend, ratio = 'short', short_ratio
        else:
            trend, ratio = 'neutral', max(long_ratio, short_ratio)

        return {
            'trend': trend,
            'ratio': round(ratio, 4),
            'long_ratio': round(long_ratio, 4),
            'short_ratio': round(short_ratio, 4),
            'weights': {c: round(w, 4) for c, w in weights.items()},
            'details': details,
            'message': describe(trend, ratio, long_ratio, short_ratio, details),
            'empty': False,
        }
    except Exception as e:  # noqa: BLE001 - 市场趋势判定异常绝不抛给调用方
        logger.warning(f'📊 [市场趋势] 判定异常（按震荡处理）: {e}')
        return _empty(f'市场趋势判定异常：{e}')


def _empty(reason: str) -> Dict[str, Any]:
    return {'trend': 'neutral', 'ratio': 0.0, 'long_ratio': 0.0, 'short_ratio': 0.0,
            'weights': {}, 'details': [], 'message': reason, 'empty': True}


def describe(trend: str, ratio: float, long_ratio: float, short_ratio: float,
             details: List[Dict[str, Any]]) -> str:
    """拼一句人话，日志与前端弹窗共用同一份文案。"""
    parts = [f"{d['coin']}{TREND_LABEL.get(d['trend'], d['trend'])}"
             f"({d['weight'] * 100:.0f}%)" for d in details]
    if trend in ('long', 'short'):
        return (f"市场趋势：{TREND_LABEL[trend]}（比率 {ratio * 100:.0f}%，"
                f"做多 {long_ratio * 100:.0f}% / 做空 {short_ratio * 100:.0f}%）"
                f"——{'、'.join(parts)}")
    return (f"市场趋势：震荡/不明（做多 {long_ratio * 100:.0f}% / "
            f"做空 {short_ratio * 100:.0f}%，均未达 {TREND_THRESHOLD * 100:.0f}%）"
            f"——{'、'.join(parts)}")


def make_market_trend_provider(settings_loader: Any) -> Any:
    """装配自动开仓过滤链（auto_trader / tracker）用的市场趋势提供者。

    替代旧 make_trend_provider（按单币日线判定）——用户 2026-12-02 口径：
    **所有趋势判断统一用静态列表加权市场趋势**，与信号自身的 symbol 无关。

    :param settings_loader: 读 signal_auto_trade_trend_filter_enabled 开关；
                            关闭时恒返回 neutral（放行），判定短路。
    """

    async def provider(_signal: Dict[str, Any]) -> str:
        settings = settings_loader() or {}
        if not bool(settings.get('signal_auto_trade_trend_filter_enabled', True)):
            return 'neutral'
        result = await get_market_trend()
        return result['trend']

    return provider
