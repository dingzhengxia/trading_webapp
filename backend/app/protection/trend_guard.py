# backend/app/protection/trend_guard.py
"""逆势开仓提示闸（手动开仓 / 控制面板计划开仓链路）。

用户口径（2026-12-02 定稿）：
- 逆势判断的基准是「市场趋势」——由 signal_scan_static_symbols
  （默认 BTC/ETH/BNB）按权重投票得出（第一个 60%、第二个 20%、
  其余均分最后的 20%；比率 ≥60% 的方向即当前趋势），公用方法见
  signals/market_trend.py；
- **所有开仓币种都做判断**（不只静态列表内的币）：开仓方向与市场趋势
  相反 → 提示确认；市场趋势震荡/不明 → 放行；
- 仍然坚持开就放行。连续 3 次「确认逆势开仓」的操作自动打开冷静期
  （复用 trade_cooldown.open_cooldown，冷静时长同一份配置）。

- 趋势判定复用 signals.trend_filter 的日线三线 EMA（经 market_trend 加权
  投票）——与自动开仓第 2.5 道闸、钉钉文案同一份实现，口径完全一致；
  各币结果带 30 分钟缓存，确认重发时第二次检查几乎免费。
- 只作用于「手动/计划开仓」；信号自动开仓的市场趋势闸见
  signals/market_trend.make_market_trend_provider（同一份公用方法）。
- 连续逆势计数：一次批量开仓（无论几个币）算一次操作，与冷静期的
  「操作」口径一致；本次全部顺势/中性则清零；用户取消不计数
  （取消时根本不会走到执行任务）。
- 与 entry_gate / trade_cooldown 同一条铁律：闸门自身异常一律放行，
  绝不因为提示功能挂掉而卡死交易。
"""
from typing import Any, Dict, List, Optional, Sequence

from loguru import logger

# 默认连续逆势确认次数阈值；settings 可用 trend_against_max_streak 覆盖
DEFAULT_MAX_STREAK = 3
SIDE_LABEL = {'buy': '做多', 'sell': '做空'}
MARKET_TREND_LABEL = {'long': '市场多头', 'short': '市场空头'}


def _load_settings() -> Dict[str, Any]:
    from ..config.config import load_settings
    return load_settings() or {}


def _save(settings: Dict[str, Any]) -> None:
    from ..config.config import save_settings
    if not save_settings(settings):
        logger.warning('逆势开仓计数写库失败（重启后计数会丢失）')


def max_streak(settings: Optional[Dict[str, Any]] = None) -> int:
    settings = settings if settings is not None else _load_settings()
    try:
        return max(1, int(settings.get('trend_against_max_streak') or DEFAULT_MAX_STREAK))
    except (TypeError, ValueError):
        return DEFAULT_MAX_STREAK


def current_streak(settings: Optional[Dict[str, Any]] = None) -> int:
    """当前已确认的逆势次数（note_confirmed 之外的只读读取，供闸门预判）。"""
    settings = settings if settings is not None else _load_settings()
    try:
        return max(0, int(settings.get('trend_against_streak') or 0))
    except (TypeError, ValueError):
        return 0


def would_trigger(streak: int, threshold: int) -> bool:
    """这次逆势确认后是否会触发冷静期（streak + 1 > threshold）。

    用户口径（2026-12-21）：当逆势次数已达上限、这次确认会进冷静期时，
    不再弹「仍要开仓」确认框让用户白点一次，而是直接拒绝并提示冷静期。
    """
    return (int(streak) + 1) > int(threshold)


def _market_trend_module():
    from ..signals.market_trend import get_market_trend
    return get_market_trend


def _against_item(coin: str, side: str, market_trend: str) -> Dict[str, Any]:
    return {'coin': coin, 'side': side,
            'side_label': SIDE_LABEL.get(side, side),
            'trend_label': MARKET_TREND_LABEL.get(market_trend, market_trend)}


async def screen_entries(exchange: Any, entries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """批量检查开仓方向 vs 市场趋势，返回逆势项列表。

    用户 2026-12-02 口径：**所有开仓币种都做判断**（不只静态列表内的币）——
    市场趋势由静态列表加权投票得出（signals/market_trend.py，公用方法），
    开仓方向与市场趋势相反 → 记入逆势；市场趋势震荡/不明 → 放行。

    :param exchange: 任意 ccxt 实例（只用于把基础币种解析成完整交易对）
    :param entries: [{'coin': 'BTC', 'side': 'buy'}]；skip（side 为空）的项由调用方过滤
    :returns: ({'against': [...], 'market': {...}}) 逆势项列表与市场趋势详情

    冷静期中直接返回空列表：冷静闸马上会拒绝开仓，不值得再查趋势。
    """
    empty = {'against': [], 'market': None}
    try:
        settings = _load_settings()
        from .trade_cooldown import cooldown_state
        if cooldown_state(settings):
            return empty
        if not entries:
            return empty

        market = await _market_trend_module()(exchange)
        if market.get('empty') or market['trend'] not in MARKET_TREND_LABEL:
            return {'against': [], 'market': market}  # 列表为空或震荡/不明：整体放行

        against: List[Dict[str, Any]] = []
        for entry in entries:
            coin = str(entry.get('coin') or '').strip().upper()
            side = str(entry.get('side') or '').strip().lower()
            if not coin or side not in SIDE_LABEL:
                continue
            want = 'long' if side == 'buy' else 'short'
            if want != market['trend']:
                against.append(_against_item(coin, side, market['trend']))
        return {'against': against, 'market': market}
    except Exception as e:  # noqa: BLE001 - 闸门故障不能阻断交易
        logger.warning(f'🧭 [逆势检查] 检查异常（放行）: {e}')
        return empty


def describe(against: Sequence[Dict[str, Any]],
             market: Optional[Dict[str, Any]] = None) -> str:
    """把逆势项与市场趋势拼成一句人话，日志与前端弹窗共用同一份文案。"""
    parts = [f"{item['coin']}（你要{item['side_label']}）"
             for item in against]
    text = '、'.join(parts)
    if market and market.get('message'):
        return f"{market['message']}；与开仓方向相反：{text}"
    return text


def note_confirmed(has_against: bool) -> Dict[str, Any]:
    """确认执行后的连亏式计数（同步函数，线程安全由任务互斥保证）。

    - has_against=False（全部顺势/中性）：清零计数；
    - has_against=True：计数 +1，达到阈值时打开冷静期并清零。
    返回 {'triggered','streak','max','minutes','message'}。
    """
    settings = _load_settings()
    threshold = max_streak(settings)
    streak = current_streak(settings)
    minutes = int(settings.get('trade_cooldown_minutes') or 60) or 60

    if not has_against:
        if streak:
            settings['trend_against_streak'] = 0
            _save(settings)
        return {'triggered': False, 'streak': 0, 'max': threshold, 'minutes': minutes,
                'message': ''}

    streak += 1
    # 用户口径（2026-12-03 更正）：「超过 3 次」才触发——第 3 次仍放行，
    # 第 4 次（streak > threshold）才自动进冷静期。
    if streak > threshold:
        from .trade_cooldown import open_cooldown
        settings['trend_against_streak'] = 0
        state = open_cooldown('auto', minutes, settings)  # 内部会把整个 settings 落库
        logger.warning(
            f'🧭 已连续 {streak} 次确认逆势开仓（超过 {threshold} 次），自动进入冷静期 {minutes} 分钟'
            f'（至 {state["until"].isoformat() if state.get("until") else "?"}）')
        return {'triggered': True, 'streak': streak, 'max': threshold, 'minutes': minutes,
                'message': f'已连续 {streak} 次逆势开仓（超过 {threshold} 次），自动进入冷静期 {minutes} 分钟，'
                           f'期间拒绝开新仓。'}

    settings['trend_against_streak'] = streak
    _save(settings)
    return {'triggered': False, 'streak': streak, 'max': threshold, 'minutes': minutes,
            'message': f'本次为逆势开仓（第 {streak}/{threshold} 次），'
                       f'超过 {threshold} 次将自动进入冷静期'}


def warn_payload(request_id: Optional[str], against: Sequence[Dict[str, Any]],
                 market: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """组装 trend_confirm_required 的 WS payload（供前端弹确认框）。"""
    settings = _load_settings()
    threshold = max_streak(settings)
    try:
        streak = int(settings.get('trend_against_streak') or 0)
    except (TypeError, ValueError):
        streak = 0
    return {
        'request_id': request_id,
        'items': list(against),
        'market_trend': (market or {}).get('trend'),
        'market_ratio': (market or {}).get('ratio'),
        'message': f'{describe(against, market)}。'
                   f'继续开仓请确认；逆势开仓超过 {threshold} 次（第 {threshold + 1} 次起）将自动进入冷静期。',
        'streak': streak,
        'max': threshold,
    }
