# backend/app/signals/service.py
"""信号引擎组装与生命周期管理（main.py lifespan 与 API 路由共用）。

- store / market_data / auto_trader / scanner / tracker / exit_executor 全部惰性单例；
- 共享 exchange 通过 get_shared_exchange 懒加载，扫描未启用时不会触达交易所；
- start/stop 供 lifespan 与 POST /api/signals/config 热应用调用；
- 行情单例由 `market_data.shared_market_data()` 持有，实盘 ATR 挂单也读这一份缓存。
"""
import asyncio
from typing import Any, Dict, Optional

from loguru import logger

from ..config.config import load_settings
from ..core.exchange_manager import get_shared_exchange
from ..core.trading_service import trading_service
from ..logic.exchange_logic_async import fetch_positions_with_pnl_async
from .auto_trader import SignalAutoTrader
from .dispatcher import SignalDispatcher
from .exit_executor import LiveExitExecutor
from .market_data import MarketDataService, shared_market_data
from .runtime import emit_signal  # noqa: F401  供外部统一导入
from .scanner import SignalScanner, build_scan_config
from .signal_store import SignalStore
from .tracker import OutcomeTracker
from .trend_filter import TrendFilter

store = SignalStore()
auto_trader: Optional[SignalAutoTrader] = None
scanner: Optional[SignalScanner] = None
tracker: Optional[OutcomeTracker] = None
exit_executor: Optional[LiveExitExecutor] = None
trend_filter: Optional[TrendFilter] = None


def get_market_data() -> MarketDataService:
    """对外暴露行情服务单例（周期报告 / 实盘 ATR 止损复用同一缓存与限流器）。

    单例由 `market_data.shared_market_data()` 管理，本函数只是稳定入口。
    """
    return shared_market_data()


def _get_trend_filter() -> TrendFilter:
    """日线趋势过滤器单例：参数与信号生成共用 build_scan_config（同一份 trend_ema）。"""
    global trend_filter
    if trend_filter is None:
        settings = load_settings()
        trend_filter = TrendFilter(
            market_data=get_market_data(),
            strategy_config=lambda: build_scan_config(load_settings()),
            cache_seconds=float(settings.get('signal_auto_trade_trend_cache_seconds', 1800) or 0),
        )
    return trend_filter


_trend_display_filter: Optional[TrendFilter] = None


def _get_trend_display_filter() -> TrendFilter:
    """展示层专用的趋势过滤器：多加一条「震荡结果缓存 60s」。

    与开仓链路的 filter 分开实例，是因为两者对 neutral 的策略相反：
    开仓链路要尽快重试（行情恢复后立刻能判定），而信号列表 10s 轮询一次，
    neutral 不缓存会让震荡币每 10 秒重拉一条日线，白烧限流额度。
    """
    global _trend_display_filter
    if _trend_display_filter is None:
        settings = load_settings()
        _trend_display_filter = TrendFilter(
            market_data=get_market_data(),
            strategy_config=lambda: build_scan_config(load_settings()),
            cache_seconds=float(settings.get('signal_auto_trade_trend_cache_seconds', 1800) or 0),
            neutral_cache_seconds=60.0,
        )
    return _trend_display_filter


# 展示层补趋势：并发上限与整体超时。信号列表是 10s 轮询的接口，
# 宁可这一轮少几个标签，也不能把接口拖成秒级等待。
_TREND_ATTACH_CONCURRENCY = 4
_TREND_ATTACH_TIMEOUT = 8.0


async def attach_daily_trend(signals: list) -> list:
    """给信号列表就地补趋势字段（纯展示用，不影响开仓决策）。

    用户 2026-12-02 口径：趋势判断统一用「市场趋势」= 静态列表加权投票
    （signals/market_trend.py）：

    - `market_trend`：'long' | 'short' | 'neutral'，所有信号共享同一个值；
    - `market_trend_ratio` / `market_trend_message`：趋势强度比率与人话文案；
    - `daily_trend`：该信号币种自身的日线趋势（参考信息，保留展示）；
    - `trend_ok`：True=顺势（自动开仓闸会放行）、False=逆势（会被拦下）、
      None=不适用（市场趋势震荡/静态列表为空，或信号本身是 neutral）——
      与自动开仓第 2.5 道闸同一口径（市场趋势）。
    - 任何一个 symbol 查询失败只让该 symbol 缺字段，绝不让接口报错。
    - 趋势是「展示的参考信息」，与 signal_auto_trade_enabled / trend_filter_enabled
      无关：自动开仓关着也照算，否则用户看不出哪些信号本来就开不了仓。
    """
    if not signals:
        return signals

    by_symbol: Dict[str, list] = {}
    for s in signals:
        sym = str(s.get('full_symbol') or s.get('symbol') or '')
        if sym:
            by_symbol.setdefault(sym, []).append(s)

    trend_filter = _get_trend_display_filter()
    semaphore = asyncio.Semaphore(_TREND_ATTACH_CONCURRENCY)

    async def one(symbol: str) -> tuple:
        async with semaphore:
            return symbol, await trend_filter.trend_of(symbol)

    try:
        pairs = await asyncio.wait_for(
            asyncio.gather(*(one(sym) for sym in by_symbol), return_exceptions=True),
            timeout=_TREND_ATTACH_TIMEOUT)
    except asyncio.TimeoutError:
        logger.debug("信号列表补日线趋势超时，本轮跳过（不影响信号本身）")
        return signals

    trends: Dict[str, str] = {}
    for pair in pairs:
        if isinstance(pair, tuple) and len(pair) == 2:
            trends[pair[0]] = pair[1]

    # 市场趋势（静态列表加权）：异常/为空时降级 neutral，不影响信号本身
    try:
        from .market_trend import get_market_trend
        market = await get_market_trend()
    except Exception as e:  # noqa: BLE001 - 展示字段失败不影响信号列表
        logger.warning(f"信号列表补市场趋势异常（跳过）: {e}")
        market = {'trend': 'neutral', 'ratio': 0.0, 'message': ''}

    for symbol, group in by_symbol.items():
        trend = trends.get(symbol)
        for s in group:
            if trend:
                s['daily_trend'] = trend
            direction = str(s.get('direction') or 'neutral').lower()
            s['market_trend'] = market['trend']
            s['market_trend_ratio'] = market.get('ratio', 0.0)
            s['market_trend_message'] = market.get('message', '')
            s['trend_ok'] = (None if market['trend'] == 'neutral' or direction == 'neutral'
                             else direction == market['trend'])
    return signals


def _signal_trend_provider():
    """自动开仓过滤链的趋势提供者（真实开仓与纸面跟踪共用同一判定）。

    用户 2026-12-02 口径：所有趋势判断统一用静态列表加权的「市场趋势」
    （signals/market_trend.py），与信号自身的 symbol 无关。
    """
    from .market_trend import make_market_trend_provider
    return make_market_trend_provider(load_settings)


def _get_auto_trader() -> SignalAutoTrader:
    global auto_trader
    if auto_trader is None:
        auto_trader = SignalAutoTrader(
            settings_loader=load_settings,
            position_provider=_fetch_positions,
            open_callback=_open_from_signal,
            trend_provider=_signal_trend_provider(),
        )
        auto_trader._store = store  # 开仓提交时更新 last_auto_open 快照
    return auto_trader


def _get_tracker() -> OutcomeTracker:
    global tracker
    if tracker is None:
        tracker = OutcomeTracker(
            settings_loader=load_settings,
            market_data=get_market_data(),
            store=store,
            trend_provider=_signal_trend_provider(),
        )
    return tracker


def _get_scanner() -> SignalScanner:
    global scanner
    if scanner is None:
        scanner = SignalScanner(
            settings_loader=load_settings,
            store=store,
            market_data=get_market_data(),
            exchange_provider=get_shared_exchange,
        )
    return scanner


async def _fetch_positions() -> list:
    """自动开仓过滤链的持仓提供者（共享 exchange，只读）。"""
    exchange = await get_shared_exchange()
    settings = load_settings()
    return await fetch_positions_with_pnl_async(exchange, settings.get('leverage', 1))


async def _close_position(full_symbol: str) -> bool:
    """实盘超时平仓：市价全平指定交易对（只对登记过的自动仓调用）。"""
    from ..core.websocket_manager import log_message
    from ..logic.exchange_logic_async import close_position_async

    exchange = await get_shared_exchange()
    return await close_position_async(exchange, full_symbol, 1.0, log_message, asyncio.Event())


# 巡检期间的占位事件：止盈止损补挂不接受外部中断，但 set_tp_sl 的接口需要一个 Event
_GUARD_STOP = asyncio.Event()


async def _guard_sltp() -> Dict[str, int]:
    """止盈止损巡检：手动与自动开仓的仓位一视同仁，缺止损就自动补挂。

    只补挂、不平仓；开关为 `signal_live_sltp_guard_enabled`（默认开）。
    行情/挂单查询失败只跳过本轮，绝不影响开仓与超时平仓。
    """
    from ..core.websocket_manager import log_message
    from ..logic.sl_tp_logic_async import ensure_positions_sltp_async

    settings = load_settings()
    if not bool(settings.get('signal_live_sltp_guard_enabled', True)):
        return {'checked': 0, 'guarded': 0, 'skipped': 0, 'failed': 0}
    exchange = await get_shared_exchange()
    positions = await fetch_positions_with_pnl_async(exchange, settings.get('leverage', 1))
    result = await ensure_positions_sltp_async(exchange, positions, settings, log_message, _GUARD_STOP)
    if result.get('guarded') or result.get('failed'):
        logger.warning(f"🛡️ 止盈止损巡检: {result}")
    return result


def _get_exit_executor() -> LiveExitExecutor:
    global exit_executor
    if exit_executor is None:
        exit_executor = LiveExitExecutor(
            settings_loader=load_settings,
            position_provider=_fetch_positions,
            close_callback=_close_position,
            sltp_guard=_guard_sltp,
        )
    return exit_executor


async def _open_from_signal(signal: Dict[str, Any]) -> bool:
    """open_callback：委托 TradingService.auto_open_from_signal，成交后登记实盘出场。"""
    config = load_settings()
    return await trading_service.auto_open_from_signal(
        signal, config,
        on_opened=lambda: _get_exit_executor().register(signal))


# ------------------------------------------------------------------ 消费循环
# 信号分发（展示/推送/开仓）统一由 SignalDispatcher 编排，service 只负责装配与生命周期。
_dispatcher: Optional[SignalDispatcher] = None


def _get_dispatcher() -> SignalDispatcher:
    global _dispatcher
    if _dispatcher is None:
        _dispatcher = SignalDispatcher(store=store, auto_trader=_get_auto_trader(),
                                       tracker=_get_tracker())
    return _dispatcher


async def start_consumer() -> None:
    _get_dispatcher().start()


async def stop_consumer() -> None:
    await _get_dispatcher().stop()


# ------------------------------------------------------------------ 生命周期
async def startup_signals() -> None:
    """FastAPI lifespan 启动：默认 signal_scan_enabled=False，不触达交易所。"""
    from . import runtime as _runtime
    _runtime.load_alert_states()
    await start_consumer()
    _get_tracker().start()
    _get_exit_executor().start()
    settings = load_settings()
    store.update_auto_status(auto_trade_enabled=bool(settings.get('signal_auto_trade_enabled', False)))
    if settings.get('signal_scan_enabled', False):
        await _get_scanner().start()
    else:
        logger.info("信号扫描未启用（默认关闭），启动时不发起任何行情请求。")


async def shutdown_signals() -> None:
    """FastAPI lifespan 关闭：停止扫描与消费循环（共享 exchange 由 main 关闭）。"""
    if scanner is not None:
        await scanner.stop()
    if tracker is not None:
        await tracker.stop()
    if exit_executor is not None:
        await exit_executor.stop()
    await stop_consumer()


async def apply_signal_config(settings: Dict[str, Any]) -> Dict[str, Any]:
    """配置热应用：扫描开关变化时启动/停止扫描循环，返回 signal_* 配置子集。"""
    store.update_auto_status(auto_trade_enabled=bool(settings.get('signal_auto_trade_enabled', False)))
    if settings.get('signal_scan_enabled', False):
        if scanner is None or not scanner.is_loop_running():
            await _get_scanner().start()
    else:
        if scanner is not None:
            await scanner.stop()
    return {k: v for k, v in settings.items() if str(k).startswith('signal_')}
