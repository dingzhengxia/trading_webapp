"""交易执行链路脱离 RestGuardian：开仓/平仓尽快完成。

背景：用户要求「开仓平仓都不受 RestGuardian 约束，尽量快速完成」。
- get_exchange_for_task()（后台交易执行专用）返回裸 ccxt，绕过 RestGuardian
  的 80ms 串行节流 + 并发 3；裸实例自带 enableRateLimit 遵守币安官方限流。
- 读接口/信号扫描/保护引擎仍走 GuardedExchange，保留 RestGuardian 保护。
- 并发上限提高：开仓 5→10，平仓 10→20。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import exchange_manager as em_module  # noqa: E402
from app.core import trading_service as ts_module  # noqa: E402
from app.core.guarded_exchange import GuardedExchange  # noqa: E402
from app.core.rest_guardian import RestGuardian  # noqa: E402
from app.core.trading_service import TradingService  # noqa: E402


class _SpyGuardian:
    def __init__(self):
        self.calls = 0

    async def call(self, func, *args, **kwargs):
        self.calls += 1
        return func(*args, **kwargs)


def test_get_exchange_with_timeout_guarded_defaults_true(monkeypatch):
    """默认 guarded=True：读接口/扫描拿到的仍是 GuardedExchange。"""
    fake_raw = object()

    async def fake_init(**kwargs):
        return fake_raw

    monkeypatch.setattr(em_module, "initialize_exchange_async", fake_init)
    monkeypatch.setattr(em_module, "shared_guardian", lambda: _SpyGuardian())

    ex = asyncio.run(em_module.get_exchange_with_timeout())
    assert isinstance(ex, GuardedExchange), "默认必须返回受保护的代理"


def test_get_exchange_with_timeout_unguarded_returns_raw(monkeypatch):
    """guarded=False：交易执行拿到裸实例（绕过 RestGuardian）。"""
    fake_raw = object()

    async def fake_init(**kwargs):
        return fake_raw

    monkeypatch.setattr(em_module, "initialize_exchange_async", fake_init)

    ex = asyncio.run(em_module.get_exchange_with_timeout(guarded=False))
    assert ex is fake_raw, "guarded=False 必须返回裸 ccxt 实例"
    assert not isinstance(ex, GuardedExchange)


def test_get_exchange_for_task_uses_raw_exchange(monkeypatch):
    """后台交易任务（get_exchange_for_task）必须走裸实例，无 RestGuardian 包装。"""
    seen = {}

    async def fake_get(timeout=20, guarded=True):
        seen['guarded'] = guarded
        return _DummyExchange()

    monkeypatch.setattr(em_module, "get_exchange_with_timeout", fake_get)

    async def run():
        async with em_module.get_exchange_for_task() as ex:
            return ex

    ex = asyncio.run(run())
    assert seen['guarded'] is False, "交易任务必须请求未包装的裸 exchange"
    assert isinstance(ex, _DummyExchange)


def test_concurrency_raised():
    """开/平仓并发已提高（不再受 RestGuardian 并发 3 限制）。"""
    service = TradingService()
    assert service.CONCURRENT_OPEN_TASKS >= 10
    assert service.CONCURRENT_CLOSE_TASKS >= 20


def test_normal_close_still_fast(guarded_pair, monkeypatch, fast_sleep):
    """所有平仓（含单方向）都走裸 exchange，不只是 side=all。"""
    raw, guarded = guarded_pair
    seen = {}

    async def fake_close(exchange, full_symbol, ratio, logger, stop_event):
        seen['exchange'] = exchange
        return True

    monkeypatch.setattr(ts_module, "close_position_async", fake_close)
    monkeypatch.setattr(ts_module.ws_manager, "broadcast", lambda *a, **k: _noop())

    service = TradingService()

    async def run():
        await service._generic_task_loop(
            [("BTC/USDC:USDC", 1.0)], 'CLOSE_ORDER', {}, '批量平仓-空')

    asyncio.run(run())
    assert seen['exchange'] is raw, "单方向平仓也必须走裸 exchange（快速执行）"


@pytest.fixture
def guarded_pair(monkeypatch):
    """返回 (裸 exchange, GuardedExchange)，get_exchange_for_task 产出裸实例。"""
    import contextlib
    raw = _DummyExchange()
    guardian = _SpyGuardian()
    guarded = GuardedExchange(raw, guardian)

    @contextlib.asynccontextmanager
    async def fake_ctx():
        yield raw  # 交易任务拿到的是裸 exchange

    monkeypatch.setattr(ts_module, "get_exchange_for_task", fake_ctx)
    return raw, guarded


class _DummyExchange:
    """最小可 close 的假 exchange。"""
    async def close(self):
        pass


async def _noop():
    return None
