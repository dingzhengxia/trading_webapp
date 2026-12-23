# backend/app/logic/sl_tp_logic_async.py
import asyncio
from typing import Optional, Set

import ccxt.async_support as ccxt

from ..config import constants
from ..core import exit_rules
from ..models.schemas import Position
from .order_id import make_client_order_id, order_client_id


def _amount_to_precision(exchange: ccxt.binanceusdm, symbol: str, amount: float) -> str:
    """数量精度转换，兼容离线 fake exchange 未实现该方法的场景。"""
    try:
        return str(exchange.amount_to_precision(symbol, amount))
    except Exception:
        return str(amount)


def _price_to_precision(exchange: ccxt.binanceusdm, symbol: str, price: float) -> str:
    """价格精度转换，兼容离线 fake exchange 未实现该方法的场景。"""
    try:
        return str(exchange.price_to_precision(symbol, price))
    except Exception:
        return str(price)


async def cancel_all_orders_async(exchange: ccxt.binanceusdm, symbol: str, async_logger=None) -> bool:
    """撤销指定交易对上的全部挂单（普通单 + 条件单）。

    ccxt 的 Binance 条件单需要传 {'stop': True} 才会走到撤销条件单的接口，
    因此这里保留两次调用；P1-7 已合并原先重复的两层包装与 3 次无谓循环。

    返回值：两次调用都成功才为 True。调用方在下单前应检查返回值，
    撤单失败时不得继续挂新单，否则会与旧条件单叠加。
    """
    ok = True
    for stop_params in (None, {'stop': True}):
        try:
            if stop_params is None:
                await exchange.cancel_all_orders(symbol)
            else:
                await exchange.cancel_all_orders(symbol, stop_params)
        except Exception as e:
            ok = False
            if async_logger:
                await async_logger(f"⚠️ {symbol} 撤销挂单失败: {e}", "warning")
    return ok


async def _recover_conditional_by_coid(exchange: ccxt.binanceusdm, symbol: str,
                                       client_order_id: str) -> Optional[dict]:
    """网络类异常后按 coid 扫挂单簿；查到即视为下单成功（R-P0-1）。"""
    if not client_order_id:
        return None
    try:
        open_orders = await exchange.fetch_open_orders(symbol)
    except Exception:  # noqa: BLE001 - 反查失败返回 None，由调用方走原重试
        return None
    for order in open_orders or []:
        if not isinstance(order, dict):
            continue
        if str((order or {}).get('symbol') or '') not in ('', symbol):
            continue
        if order_client_id(order) == client_order_id:
            return order
    return None


async def _place_trailing_stop_order(
        exchange: ccxt.binanceusdm,
        symbol: str,
        side: str,
        amount: float,
        callback_rate: float,
        async_logger,
        position_side: Optional[str] = None,
):
    """移动止盈下单（阶梯式降级）。

    R-P0-1：带 TS 前缀的 clientOrderId；遇网络类错误先按 coid 反查挂单簿，
    查到即视为成功，查不到才走原有降级重试。
    """
    amount_str = _amount_to_precision(exchange, symbol, amount)

    user_rate = max(0.1, min(20.0, float(callback_rate)))
    rates_to_try = [user_rate]

    # 用户设定大于 5.0 时进行细粒度降级：10 -> 9 -> ... -> 5
    if user_rate > 5.0:
        curr = user_rate - 1.0
        while curr > 5.0:
            rates_to_try.append(round(curr, 1))
            curr -= 1.0
        rates_to_try.append(5.0)

    # 添加保底
    if 2.0 not in rates_to_try and user_rate > 2.0:
        rates_to_try.append(2.0)

    for rate in rates_to_try:
        coid = make_client_order_id('TS', symbol)
        params = {
            'callbackRate': rate,
            'reduceOnly': True,
            'newClientOrderId': coid,
        }
        if position_side:
            params['positionSide'] = position_side
        for attempt in range(2):
            try:
                return await exchange.create_order(
                    symbol, constants.ORDER_TYPE_TRAILING_STOP, side, amount_str, None, params
                )
            except (ccxt.RequestTimeout, ccxt.NetworkError, ccxt.ExchangeNotAvailable) as e:
                recovered = await _recover_conditional_by_coid(exchange, symbol, coid)
                if isinstance(recovered, dict) and recovered.get('id'):
                    await async_logger(
                        f"🔁 {symbol} 移动止盈网络异常（{type(e).__name__}）后按 clientOrderId "
                        f"反查到订单 {recovered.get('id')}，视为下单成功。", "warning")
                    return recovered
                await async_logger(
                    f"⚠️ {symbol} 移动止盈网络异常（第 {attempt + 1}/2 次），可重试: "
                    f"{type(e).__name__}", "warning")
                continue
            except Exception as e:
                err = str(e)
                # 情况A: 交易所明确拒绝这个比率 (-2007)，降级到下一个比率
                if '-2007' in err or 'Invalid callBack rate' in err:
                    await async_logger(f"⚠️ {symbol} 移动止盈回调率 {rate}% 被拒，尝试降级。", "warning")
                    break
                # 情况B: 订单拥堵 (-4045 / -4130)，清理后重试当前比率
                elif '-4045' in err or '-4130' in err:
                    await cancel_all_orders_async(exchange, symbol, async_logger)
                    await asyncio.sleep(1.0)
                    continue
                # 情况C: 其他错误
                else:
                    await async_logger(f"❌ {symbol} 移动止盈出错: {err}", "error")
                    return False

    await async_logger(f"❌ {symbol} 即使降级到 {rates_to_try[-1]}% 也无法下单。", "error")
    return False


async def _place_conditional_order_async(
        exchange: ccxt.binanceusdm,
        symbol: str,
        side: str,
        amount: float,
        trigger_price: float,
        order_type: str,
        async_logger,
        position_side: Optional[str] = None,
        client_order_id: Optional[str] = None,
):
    """提交 reduce-only 条件单（STOP_MARKET / TAKE_PROFIT_MARKET）。

    R-P0-1：带 SL/TP 前缀的 clientOrderId；遇网络类错误先按 coid 反查挂单簿，
    查到即视为成功，查不到才走现有重试。
    """
    price_str = _price_to_precision(exchange, symbol, trigger_price)
    amount_str = _amount_to_precision(exchange, symbol, amount)
    if client_order_id:
        coid = client_order_id
    else:
        coid = make_client_order_id('TP' if 'TAKE_PROFIT' in str(order_type).upper() else 'SL', symbol)
    params = {'stopPrice': price_str, 'reduceOnly': True, 'workingType': 'MARK_PRICE',
              'newClientOrderId': coid}
    if position_side:
        params['positionSide'] = position_side

    for attempt in range(3):
        try:
            return await exchange.create_order(symbol, order_type, side, amount_str, None, params)
        except (ccxt.RequestTimeout, ccxt.NetworkError, ccxt.ExchangeNotAvailable) as e:
            recovered = await _recover_conditional_by_coid(exchange, symbol, coid)
            if isinstance(recovered, dict) and recovered.get('id'):
                await async_logger(
                    f"🔁 {symbol} 条件单 {order_type} 网络异常（{type(e).__name__}）后按 clientOrderId "
                    f"反查到订单 {recovered.get('id')}，视为下单成功。", "warning")
                return recovered
            await async_logger(
                f"⚠️ {symbol} 条件单 {order_type} 网络异常（第 {attempt + 1}/3 次），可重试: "
                f"{type(e).__name__}", "warning")
            continue
        except Exception as e:
            err = str(e)
            if '-4045' in err or '-4130' in err or 'limit' in err:
                await cancel_all_orders_async(exchange, symbol, async_logger)
                await asyncio.sleep(1.0)
                continue
            await async_logger(f"❌ {symbol} 条件单 {order_type} 下单失败: {err}", "error")
            return False
    await async_logger(f"❌ {symbol} 条件单 {order_type} 重试后仍失败。", "error")
    return False


async def _resolve_atr(full_symbol: str, config: dict, async_logger) -> float | None:
    """取实盘 ATR（走共享行情服务，带缓存与限流）。失败返回 None，由调用方回退百分比口径。

    周期优先跟随**信号自身周期**（`_signal_timeframe`，由 auto_open_from_signal 透传），
    其次才是全局 `signal_live_exit_timeframe`。两者不一致会让 1h 信号用 4h 的 ATR，
    止损宽一倍、单笔风险翻倍。
    """
    signal_tf = str(config.get('_signal_timeframe') or '').lower()
    timeframe = signal_tf if exit_rules.timeframe_ms(signal_tf) else \
        str(config.get('signal_live_exit_timeframe') or '4h')
    try:
        from ..signals.market_data import shared_market_data
        return await shared_market_data().atr_at(full_symbol, timeframe)
    except Exception as e:  # noqa: BLE001 - 行情失败不能影响挂单主流程
        await async_logger(f"⚠️ {full_symbol} 获取 ATR({timeframe}) 失败: {e}", "warning")
        return None


def _hedge_position_side(exchange, is_long: bool):
    """hedge 模式下的 positionSide（跟随持仓方向）；单向返回 None（不携带）。

    late import 避免 sl_tp → exchange_logic 的模块级循环依赖（先例：_resolve_atr）。
    """
    from .exchange_logic_async import position_side_for
    return position_side_for(
        exchange, constants.ORDER_SIDE_BUY if is_long else constants.ORDER_SIDE_SELL)


async def set_tp_sl_for_position_async(exchange: ccxt.binanceusdm, position: Position, config: dict, async_logger,
                                       stop_event: asyncio.Event) -> bool:
    """兼容占位：系统已收敛为只使用仓位保护 v2。

    旧链路会按交易所均价撤旧单、重挂按均价计算的 SL/TP，与「每笔开仓独立止盈止损」
    冲突，因此这里不再下任何固定条件单。真正的止盈止损由 protection/runner.py
    按 lot 独立计算并挂 reduceOnly STOP；返回 True 仅表示「无需本链路处理」，
    避免开仓流程误判为裸仓而触发自动平仓。
    """
    await async_logger(
        f"ℹ️ {getattr(position, 'symbol', '')} 固定止盈止损条件单已停用，"
        f"止盈止损由仓位保护 v2 按每笔开仓独立管理。", "info")
    return True


# 能兜住反向风险的条件单类型（止盈单不算保护，不能替代止损）
PROTECTIVE_ORDER_TYPES = {'STOP_MARKET', 'STOP', 'TRAILING_STOP_MARKET', 'TRAILING_STOP'}


def has_protective_order(orders: list, full_symbol: str, is_long: bool) -> bool:
    """判断某交易对是否已有 reduce-only 的止损/移动止损挂单。

    只认止损类：止盈单（TAKE_PROFIT_MARKET）不提供下行保护，不能算已挂保护。
    字段兼容 ccxt 统一结构（order['type']/['side']/['reduceOnly']）与交易所原始
    `info`（`type`/`side`/`reduceOnly`），两者任一命中即可。
    """
    target = str(full_symbol or '').upper()
    want_side = constants.ORDER_SIDE_SELL if is_long else constants.ORDER_SIDE_BUY
    for order in orders or []:
        if not isinstance(order, dict):
            continue
        if str(order.get('symbol') or '').upper() != target:
            continue
        info = order.get('info') or {}
        order_type = str(order.get('type') or info.get('type') or '').upper()
        if order_type not in PROTECTIVE_ORDER_TYPES:
            continue
        side = str(order.get('side') or info.get('side') or '').lower()
        if side and side != want_side:
            continue
        reduce_only = order.get('reduceOnly')
        if reduce_only is None:
            reduce_only = info.get('reduceOnly')
        if str(reduce_only).lower() in ('false', '0', 'no'):
            continue
        return True
    return False


async def ensure_positions_sltp_async(exchange: ccxt.binanceusdm, positions: list, config: dict,
                                      async_logger, stop_event: asyncio.Event) -> dict:
    """巡检所有持仓的止盈止损，缺止损的自动补挂（手动/自动开仓一视同仁）。

    这是「挂单失败」与「人为撤单」的兜底：开仓时 `process_order_with_sl_tp_async`
    已经挂过一次，但网络抖动、交易所拒绝或撤单冲突都可能让仓位裸奔；本函数每轮
    拉一次全量挂单，只对**完全没有止损**的仓位重新执行 `set_tp_sl_for_position_async`
    （它内部会先撤后挂，已有止损的仓位被跳过，不会重复叠加）。

    返回 {'checked': n, 'guarded': n, 'skipped': n, 'failed': n}。
    """
    # 固定条件单链路已停用：巡检不再消耗 REST 配额，止损补挂由 v2 每 3 秒自检完成。
    live = [p for p in (positions or []) if float(getattr(p, 'contracts', 0) or 0) > 0]
    return {'checked': len(live), 'guarded': 0, 'skipped': len(live), 'failed': 0}


async def cleanup_orphan_sltp_orders_async(exchange: ccxt.binanceusdm, active_symbols: Set[str], async_logger) -> int:
    """清理"已无持仓的交易对"上残留的条件单/挂单。

    覆盖三本账：普通挂单、旧版条件单（stop=True）、新版 Algo 条件单
    （fapiPrivateGetOpenAlgoOrders）。2026-12-23 事故：只扫 fetch_open_orders()
    漏掉全部 STOP_MARKET 条件单，导致 6 个仓位上堆了 37 张孤儿止损单。
    任何查询/撤销失败都只记录日志，不影响同步 SL/TP 主流程。
    """
    active_upper = {str(symbol).upper() for symbol in (active_symbols or set())}
    open_orders = []
    seen = set()

    def _add(batch) -> None:
        for order in batch or []:
            if not isinstance(order, dict):
                continue
            oid = str(order.get('id') or order.get('algoId') or '')
            key = oid or f'anon-{len(seen)}'
            if key in seen:
                continue
            seen.add(key)
            open_orders.append(order)

    # 1) 普通挂单 + 旧版 stop 条件单
    for params in (None, {'stop': True}):
        try:
            _add(await exchange.fetch_open_orders(None, None, None, params))
        except Exception as e:
            await async_logger(f"⚠️ 获取挂单失败（params={params}），跳过: {e}", "warning")

    # 2) 新版 Algo 条件单（algoId 字段，symbol 为交易所格式如 BTCUSDC）
    if hasattr(exchange, 'fapiPrivateGetOpenAlgoOrders'):
        try:
            response = await exchange.fapiPrivateGetOpenAlgoOrders({})
            raw = response if isinstance(response, list) else (
                (response or {}).get('orders') or (response or {}).get('data') or [])
            markets = getattr(exchange, 'markets', None) or {}
            id_to_symbol = {str(m.get('id')).upper(): s for s, m in markets.items()
                            if isinstance(m, dict) and m.get('id')}
            normalized = []
            for o in raw:
                if not isinstance(o, dict):
                    continue
                ex_sym = str(o.get('symbol') or '').upper()
                normalized.append({
                    'id': str(o.get('algoId') or o.get('id') or ''),
                    'symbol': id_to_symbol.get(ex_sym, ex_sym),
                    'type': str(o.get('type') or '').upper(),
                    'side': str(o.get('side') or '').lower(),
                    'stopPrice': o.get('triggerPrice'),
                    '_cancel_via': 'algo',
                })
            _add(normalized)
        except Exception as e:
            await async_logger(f"⚠️ 获取 Algo 条件单失败，跳过: {e}", "warning")

    orphan_orders = []
    for order in open_orders or []:
        symbol = str((order or {}).get('symbol') or '')
        if symbol and symbol.upper() not in active_upper:
            orphan_orders.append(order)

    cancelled_count = 0
    for order in orphan_orders:
        oid = order.get('id')
        if not oid:
            continue
        try:
            if order.get('_cancel_via') == 'algo':
                market_id = (getattr(exchange, 'market', lambda _s: {})(
                    order.get('symbol')) or {}).get('id', order.get('symbol'))
                await exchange.fapiPrivateDeleteAlgoOrder(
                    {'symbol': market_id, 'algoId': str(oid)})
            else:
                await exchange.cancel_order(oid, order.get('symbol'))
            cancelled_count += 1
        except Exception as e:
            await async_logger(f"⚠️ 撤销孤儿挂单失败 {order.get('symbol')} {oid}: {e}", "warning")

    if cancelled_count:
        await async_logger(f"🧹 已清理 {cancelled_count} 个无持仓交易对的孤儿条件单。", "info")
    return cancelled_count
