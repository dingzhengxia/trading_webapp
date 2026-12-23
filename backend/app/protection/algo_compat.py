# backend/app/protection/algo_compat.py
"""币安条件单（STOP_MARKET）接口兼容层。

背景：monitor 依赖币安新版 Algo Order 接口（fapiPrivateGetOpenAlgoOrders /
fapiPrivatePostAlgoOrder / fapiPrivateDeleteAlgoOrder）。部分 ccxt 版本（如 4.3.x）
尚未包含这些方法，直接调用会抛 RuntimeError，导致整个仓位保护无法启动。

本模块统一封装三件事，让引擎逻辑保持零改动：
1. 查询该交易对上的条件单 → 统一成 Algo 风格的字段（algoId/clientAlgoId/orderType/...）；
2. 下达「全平型」STOP_MARKET（closePosition=True，随仓位自动调整数量）；
3. 撤销条件单。

有 Algo 接口走 Algo，没有则退回 ccxt 标准条件单（create_order/fetch_open_orders/
cancel_order），两者对引擎完全等价。
"""
from typing import Any, Dict, List

from loguru import logger

from ..core.guarded_exchange import raw_rest_method

_ALGO_METHODS = (
    "fapiPrivateGetOpenAlgoOrders",
    "fapiPrivatePostAlgoOrder",
    "fapiPrivateDeleteAlgoOrder",
)

_warned = False


def supports_algo(exchange: Any) -> bool:
    """当前 ccxt 版本是否支持币安 Algo Order 接口。"""
    return all(hasattr(exchange, name) for name in _ALGO_METHODS)


def _warn_once() -> None:
    global _warned
    if _warned:
        return
    _warned = True
    logger.warning(
        "⚠️ 当前 CCXT 版本不支持币安 Algo Order 接口，仓位保护将使用旧版条件单接口"
        "（STOP_MARKET + closePosition），功能等价但建议升级 ccxt。")


def _normalize_legacy_order(order: Dict[str, Any]) -> Dict[str, Any]:
    """把 ccxt 标准条件单转成引擎识别的 Algo 字段结构。"""
    info = order.get("info") if isinstance(order.get("info"), dict) else {}
    return {
        "algoId": order.get("id"),
        "clientAlgoId": order.get("clientOrderId") or info.get("clientOrderId"),
        "symbol": order.get("symbol"),
        "side": str(order.get("side") or "").upper(),
        "orderType": str(order.get("type") or "").upper(),
        "algoStatus": str(order.get("status") or "").upper(),
        "triggerPrice": order.get("stopPrice") or order.get("triggerPrice"),
        "positionSide": info.get("positionSide"),
        "raw": order,
        "_source": "legacy",
    }


async def fetch_open_algo_orders(exchange: Any, symbol: str, conf: Dict[str, Any],
                                 rest: Any) -> List[Dict[str, Any]]:
    """查询指定交易对的全部未触发条件单（Algo + 旧版条件单两本账合并、去重）。

    币安新旧两套条件单接口并存：``POST /fapi/v1/algoOrder`` 的单只出现在
    ``GET /fapi/v1/openAlgoOrders``，而旧版 ``create_order(STOP_MARKET)`` 挂的
    单只在 ``fetch_open_orders(..., {'stop': True})`` 里返回。只查其中一本账
    会导致旧单「查不到 → 撤不掉 → 每次移动止损又挂新单」，日积月累堆出几十张
    重复 STOP（2026-12-23：6 个仓位对 37 张止损单）。两本账一起查并按单号去重，
    再配合 ``cancel_algo_order`` 按 ``_source`` 分派撤单，才能彻底收敛。
    """
    merged: List[Dict[str, Any]] = []
    seen: set = set()

    def _add(items: List[Dict[str, Any]]) -> None:
        for o in items or []:
            if not isinstance(o, dict):
                continue
            oid = str(o.get("algoId") or o.get("id") or "")
            # 无单号的异常单也保留，避免漏撤
            key = oid or f"anon-{len(seen)}"
            if key in seen:
                continue
            seen.add(key)
            merged.append(o)

    if supports_algo(exchange):
        market_id = exchange.market(symbol)["id"]
        response = await rest.call(
            raw_rest_method(exchange, 'fapiPrivateGetOpenAlgoOrders'), {"symbol": market_id},
            priority="NORMAL", conf=conf)
        if isinstance(response, dict):
            response = response.get("orders") or response.get("data") or []
        _add([{**o, "_source": "algo"} for o in (response or []) if isinstance(o, dict)])
        # 旧版条件单兜底查询：失败不能影响已拿到的 Algo 单
        try:
            legacy = await rest.call(
                raw_rest_method(exchange, 'fetch_open_orders'), symbol, None, None, {"stop": True},
                priority="NORMAL", conf=conf)
            _add([_normalize_legacy_order(o) for o in (legacy or [])])
        except Exception as exc:  # noqa: BLE001 - 兼容不支持 stop 参数的 exchange/fake
            logger.debug(f"[{symbol}] 旧版条件单查询跳过: {exc}")
        return merged

    _warn_once()
    orders = await rest.call(
        raw_rest_method(exchange, 'fetch_open_orders'), symbol, None, None, {"stop": True},
        priority="NORMAL", conf=conf)
    return [_normalize_legacy_order(o) for o in (orders or [])]


async def create_close_position_stop(exchange: Any, symbol: str, side: str,
                                     position_side: str, stop_price: float,
                                     client_id: str, conf: Dict[str, Any],
                                     rest: Any) -> Dict[str, Any]:
    """下达「全平型」STOP_MARKET 灾难止损单（closePosition=True）。"""
    trigger_str = exchange.price_to_precision(symbol, stop_price)
    order_side = "SELL" if side == "long" else "BUY"

    if supports_algo(exchange):
        params = {
            "algoType": "CONDITIONAL", "symbol": exchange.market(symbol)["id"],
            "side": order_side,
            "type": "STOP_MARKET", "positionSide": position_side,
            "triggerPrice": trigger_str,
            "workingType": "MARK_PRICE", "closePosition": "true",
            "clientAlgoId": client_id,
        }
        return await rest.call(raw_rest_method(exchange, 'fapiPrivatePostAlgoOrder'), params,
                               priority="HIGH", conf=conf)

    _warn_once()
    params = {
        "stopPrice": trigger_str,
        "closePosition": True,
        "workingType": "MARK_PRICE",
        "newClientOrderId": client_id,
    }
    if position_side and position_side != "BOTH":
        params["positionSide"] = position_side
    return await rest.call(
        raw_rest_method(exchange, 'create_order'), symbol, "STOP_MARKET",
        "sell" if side == "long" else "buy", None, None, params,
        priority="HIGH", conf=conf)


async def create_quantity_stop(exchange: Any, symbol: str, side: str,
                               position_side: str, stop_price: float, quantity: float,
                               client_id: str, conf: Dict[str, Any],
                               rest: Any) -> Dict[str, Any]:
    """下达「指定数量」STOP_MARKET（reduceOnly），用于每一笔开仓独立兜底。

    与 `create_close_position_stop`（closePosition=True，随总仓位浮动）不同：
    每笔 lot 的数量固定为自己的剩余仓位，避免一笔的止损把其它笔一起平掉。
    """
    trigger_str = exchange.price_to_precision(symbol, stop_price)
    qty_str = exchange.amount_to_precision(symbol, quantity)
    order_side = "SELL" if side == "long" else "BUY"

    if supports_algo(exchange):
        params = {
            "algoType": "CONDITIONAL", "symbol": exchange.market(symbol)["id"],
            "side": order_side, "type": "STOP_MARKET", "positionSide": position_side,
            "triggerPrice": trigger_str, "workingType": "MARK_PRICE",
            "quantity": qty_str, "reduceOnly": "true", "clientAlgoId": client_id,
        }
        return await rest.call(raw_rest_method(exchange, 'fapiPrivatePostAlgoOrder'), params,
                               priority="HIGH", conf=conf)

    _warn_once()
    params = {
        "stopPrice": trigger_str, "reduceOnly": True, "workingType": "MARK_PRICE",
        "newClientOrderId": client_id,
    }
    if position_side and position_side != "BOTH":
        params["positionSide"] = position_side
    return await rest.call(
        raw_rest_method(exchange, 'create_order'), symbol, "STOP_MARKET",
        "sell" if side == "long" else "buy", qty_str, None, params,
        priority="HIGH", conf=conf)


async def cancel_algo_order(exchange: Any, symbol: str, algo_id: Any,
                            conf: Dict[str, Any], rest: Any,
                            source: str = "algo") -> Any:
    """撤销条件单：Algo 单走 DELETE algoOrder，旧版条件单走 cancel_order。

    ``source`` 来自 ``fetch_open_algo_orders`` 归一化结果的 ``_source`` 字段；
    未知/缺省时仍按 Algo 接口撤（兼容旧调用方）。
    """
    if supports_algo(exchange) and source != "legacy":
        market_id = exchange.market(symbol)["id"]
        return await rest.call(
            raw_rest_method(exchange, 'fapiPrivateDeleteAlgoOrder'),
            {"symbol": market_id, "algoId": str(algo_id)},
            priority="HIGH", conf=conf)

    _warn_once()
    return await rest.call(raw_rest_method(exchange, 'cancel_order'), str(algo_id), symbol,
                           priority="HIGH", conf=conf)
