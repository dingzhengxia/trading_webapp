# backend/app/protection/trend_guard.py
"""逆势开仓提示闸（手动开仓 / 控制面板计划开仓链路）。

用户口径（2026-12-02）：开仓时如果币种日线趋势与开仓方向相反，
给一个提示让用户确认；仍然坚持开就放行。连续 3 次「确认逆势开仓」的
操作自动打开冷静期（复用 trade_cooldown.open_cooldown，冷静时长同一份配置）。

- 趋势判定复用 signals.trend_filter 的日线三线 EMA——与自动开仓第 2.5 道
  闸、钉钉文案同一份实现，口径完全一致；结果带 30 分钟缓存，确认重发时
  第二次检查几乎免费。
- 检查范围只限 signal_scan_static_symbols（信号扫描静态列表，默认
  BTC/ETH/BNB）；列表外的币不检查。只作用于「手动/计划开仓」；信号自动
  开仓本来就有趋势过滤器硬拦截，不存在"提示后坚持开"的语义，不接入本闸。
- 连续逆势计数：一次批量开仓（无论几个币）算一次操作，与冷静期的
  「操作」口径一致；本次全部顺势/中性则清零；用户取消不计数
  （取消时根本不会走到执行任务）。
- 与 entry_gate / trade_cooldown 同一条铁律：闸门自身异常一律放行，
  绝不因为提示功能挂掉而卡死交易。
"""
import asyncio
from typing import Any, Dict, List, Optional, Sequence

from loguru import logger

# 默认连续逆势确认次数阈值；settings 可用 trend_against_max_streak 覆盖
DEFAULT_MAX_STREAK = 3
SIDE_LABEL = {'buy': '做多', 'sell': '做空'}
TREND_LABEL = {'long': '多头', 'short': '空头'}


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


def _trend_filter():
    """复用信号链路的日线趋势过滤器（延迟 import 避免循环依赖）。"""
    from ..signals.service import _get_trend_filter
    return _get_trend_filter()


async def _trend_of(full_symbol: str) -> str:
    """日线趋势 'long' | 'short' | 'neutral'；异常一律 neutral（放行）。"""
    try:
        return await _trend_filter().trend_of(full_symbol)
    except Exception as e:  # noqa: BLE001 - 闸门故障不能阻断交易
        logger.warning(f'🧭 [逆势检查] {full_symbol} 趋势判定异常（放行）: {e}')
        return 'neutral'


def _against_item(coin: str, full_symbol: str, side: str, trend: str) -> Dict[str, Any]:
    return {'coin': coin, 'full_symbol': full_symbol, 'side': side,
            'side_label': SIDE_LABEL.get(side, side),
            'trend_label': TREND_LABEL.get(trend, trend)}


async def screen_entries(exchange: Any, entries: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """批量检查开仓方向 vs 日线趋势，返回逆势项列表。

    检查范围只限「信号扫描静态列表」signal_scan_static_symbols
    （用户 2026-12-02 口径：静态列表里配了哪些币就只查哪些，默认 BTC/ETH/BNB）；
    列表外的币不做趋势判断，直接放行；列表为空 = 功能整体不检查。

    :param exchange: 任意 ccxt 实例（只用于把基础币种解析成完整交易对）
    :param entries: [{'coin': 'BTC', 'side': 'buy'}]；skip（side 为空）的项由调用方过滤
    :returns: [{'coin','full_symbol','side','side_label','trend_label'}]

    冷静期中直接返回空列表：冷静闸马上会拒绝开仓，不值得再查趋势；
    震荡/未知趋势 neutral 一律放行（与 trend_filter 口径一致）。
    """
    try:
        settings = _load_settings()
        from .trade_cooldown import cooldown_state
        if cooldown_state(settings):
            return []
        if not entries:
            return []

        # 静态列表（与信号扫描实时推送同一份配置），列表外币种不检查
        scope = {str(c or '').strip().upper()
                 for c in (settings.get('signal_scan_static_symbols') or [])}
        if not scope:
            return []

        from ..logic.utils import resolve_symbol_details

        against: List[Dict[str, Any]] = []
        for entry in entries:
            coin = str(entry.get('coin') or '').strip().upper()
            side = str(entry.get('side') or '').strip().lower()
            if not coin or side not in SIDE_LABEL:
                continue
            if coin not in scope:
                continue  # 静态列表外：不做逆势判断（用户口径）
            full_symbol, _quote = resolve_symbol_details(exchange, coin)
            if not full_symbol:
                continue  # 解析不出交易对：交给下单链路自己报错
            want = 'long' if side == 'buy' else 'short'
            trend = await _trend_of(full_symbol)
            if trend in TREND_LABEL and trend != want:
                against.append(_against_item(coin, full_symbol, side, trend))
        return against
    except Exception as e:  # noqa: BLE001 - 闸门故障不能阻断交易
        logger.warning(f'🧭 [逆势检查] 检查异常（放行）: {e}')
        return []


def describe(against: Sequence[Dict[str, Any]]) -> str:
    """把逆势项列表拼成一句人话，日志与前端弹窗共用同一份文案。"""
    parts = [f"{item['coin']}（日线{item['trend_label']}，你要{item['side_label']}）"
             for item in against]
    return '、'.join(parts)


def note_confirmed(has_against: bool) -> Dict[str, Any]:
    """确认执行后的连亏式计数（同步函数，线程安全由任务互斥保证）。

    - has_against=False（全部顺势/中性）：清零计数；
    - has_against=True：计数 +1，达到阈值时打开冷静期并清零。
    返回 {'triggered','streak','max','minutes','message'}。
    """
    settings = _load_settings()
    threshold = max_streak(settings)
    streak = 0
    try:
        streak = int(settings.get('trend_against_streak') or 0)
    except (TypeError, ValueError):
        streak = 0
    minutes = int(settings.get('trade_cooldown_minutes') or 60) or 60

    if not has_against:
        if streak:
            settings['trend_against_streak'] = 0
            _save(settings)
        return {'triggered': False, 'streak': 0, 'max': threshold, 'minutes': minutes,
                'message': ''}

    streak += 1
    if streak >= threshold:
        from .trade_cooldown import open_cooldown
        settings['trend_against_streak'] = 0
        state = open_cooldown('auto', minutes, settings)  # 内部会把整个 settings 落库
        logger.warning(
            f'🧭 已连续 {threshold} 次确认逆势开仓，自动进入冷静期 {minutes} 分钟'
            f'（至 {state["until"].isoformat() if state.get("until") else "?"}）')
        return {'triggered': True, 'streak': threshold, 'max': threshold, 'minutes': minutes,
                'message': f'已连续 {threshold} 次逆势开仓，自动进入冷静期 {minutes} 分钟，'
                           f'期间拒绝开新仓。'}

    settings['trend_against_streak'] = streak
    _save(settings)
    return {'triggered': False, 'streak': streak, 'max': threshold, 'minutes': minutes,
            'message': f'本次为逆势开仓（第 {streak}/{threshold} 次），'
                       f'达到 {threshold} 次将自动进入冷静期'}


def warn_payload(request_id: Optional[str], against: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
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
        'message': f'以下币种日线趋势与开仓方向相反：{describe(against)}。'
                   f'继续开仓请确认；累计确认逆势开仓 {threshold} 次将自动进入冷静期。',
        'streak': streak,
        'max': threshold,
    }
