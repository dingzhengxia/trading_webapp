# tests/test_market_trend.py
"""市场趋势（静态列表加权投票）公用方法。

权重口径（用户 2026-12-02 定稿）：第一个 60%、第二个 20%、第三个 20%，
更多币均分最后的 20%；比率 ≥60% 的方向即当前市场趋势。
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.signals import market_trend as mt  # noqa: E402


@pytest.fixture(autouse=True)
def clear_cache():
    mt._RESULT_CACHE.clear()
    yield
    mt._RESULT_CACHE.clear()


# ---------------------------------------------------------------- compute_weights
def test_weights_three_coins():
    assert mt.compute_weights(['BTC', 'ETH', 'BNB']) == {'BTC': 0.6, 'ETH': 0.2, 'BNB': 0.2}


def test_weights_four_coins_split_tail():
    w = mt.compute_weights(['BTC', 'ETH', 'BNB', 'SOL'])
    assert w['BTC'] == pytest.approx(0.6)
    assert w['ETH'] == pytest.approx(0.2)
    assert w['BNB'] == pytest.approx(0.1)
    assert w['SOL'] == pytest.approx(0.1)
    assert sum(w.values()) == pytest.approx(1.0)


def test_weights_two_coins_normalized():
    w = mt.compute_weights(['BTC', 'ETH'])
    assert w['BTC'] == pytest.approx(0.75)
    assert w['ETH'] == pytest.approx(0.25)


def test_weights_single_and_dedup():
    assert mt.compute_weights(['BTC']) == {'BTC': 1.0}
    assert mt.compute_weights(['BTC', 'btc', 'BTC']) == {'BTC': 1.0}
    assert mt.compute_weights([]) == {}


# ---------------------------------------------------------------- get_market_trend
class _FakeExchange:
    markets = {
        'BTC/USDC:USDC': {'symbol': 'BTC/USDC:USDC'},
        'ETH/USDT:USDT': {'symbol': 'ETH/USDT:USDT'},
        'BNB/USDT:USDT': {'symbol': 'BNB/USDT:USDT'},
    }


class _FakeFilter:
    def __init__(self, mapping):
        self.mapping = mapping

    async def trend_of(self, symbol):
        return self.mapping.get(symbol, 'neutral')


def _patch(monkeypatch, mapping):
    monkeypatch.setattr(mt, '_trend_filter', lambda: _FakeFilter(mapping))


def test_vote_market_long(monkeypatch):
    # BTC 多(60) → 比率 60% 达标 → 市场多头（即使 ETH/BNB 都是空头）
    _patch(monkeypatch, {'BTC/USDC:USDC': 'long', 'ETH/USDT:USDT': 'short',
                         'BNB/USDT:USDT': 'short'})
    r = asyncio.run(mt.get_market_trend(_FakeExchange(), ['BTC', 'ETH', 'BNB']))
    assert r['trend'] == 'long'
    assert r['ratio'] == pytest.approx(0.6)
    assert r['long_ratio'] == pytest.approx(0.6) and r['short_ratio'] == pytest.approx(0.4)


def test_vote_below_threshold_neutral(monkeypatch):
    # BTC 震荡(60 不计入)、ETH 多(20)、BNB 空(20)：两方向都 < 60% → 市场趋势不明
    _patch(monkeypatch, {'BTC/USDC:USDC': 'neutral', 'ETH/USDT:USDT': 'long',
                         'BNB/USDT:USDT': 'short'})
    r = asyncio.run(mt.get_market_trend(_FakeExchange(), ['BTC', 'ETH', 'BNB']))
    assert r['trend'] == 'neutral'
    assert r['long_ratio'] == pytest.approx(0.2) and r['short_ratio'] == pytest.approx(0.2)


def test_vote_neutral_dilutes(monkeypatch):
    # BTC 多(60) + ETH 震荡(20) + BNB 空(20)：多 60% 达标
    _patch(monkeypatch, {'BTC/USDC:USDC': 'long', 'ETH/USDT:USDT': 'neutral',
                         'BNB/USDT:USDT': 'short'})
    r = asyncio.run(mt.get_market_trend(_FakeExchange(), ['BTC', 'ETH', 'BNB']))
    assert r['trend'] == 'long'


def test_empty_static_list(monkeypatch):
    r = asyncio.run(mt.get_market_trend(_FakeExchange(), []))
    assert r['trend'] == 'neutral' and r['empty'] and not r['details']


def test_exception_degrades_to_neutral(monkeypatch):
    def boom(coins):
        raise RuntimeError('boom')

    monkeypatch.setattr(mt, 'compute_weights', boom)
    r = asyncio.run(mt.get_market_trend(_FakeExchange(), ['BTC']))
    assert r['trend'] == 'neutral' and r['empty']


def test_result_cached(monkeypatch):
    calls = []

    class _Counting(_FakeFilter):
        async def trend_of(self, symbol):
            calls.append(symbol)
            return 'long'

    monkeypatch.setattr(mt, '_trend_filter', lambda: _Counting({}))
    asyncio.run(mt.get_market_trend(_FakeExchange(), ['BTC', 'ETH', 'BNB']))
    asyncio.run(mt.get_market_trend(_FakeExchange(), ['BTC', 'ETH', 'BNB']))
    assert len(calls) == 3  # 第二次走 60s 整体缓存


# ---------------------------------------------------------------- provider
def test_market_trend_provider(monkeypatch):
    async def fake(exchange=None, symbols=None):
        return {'trend': 'short', 'ratio': 0.8}

    monkeypatch.setattr(mt, 'get_market_trend', fake)
    provider = mt.make_market_trend_provider(lambda: {'signal_auto_trade_trend_filter_enabled': True})
    # 与信号自身 symbol 无关，恒返回市场趋势
    assert asyncio.run(provider({'symbol': 'AAA'})) == 'short'
    assert asyncio.run(provider({'symbol': 'BBB'})) == 'short'


def test_market_trend_provider_disabled(monkeypatch):
    async def fake(exchange=None, symbols=None):
        raise AssertionError('开关关闭时不应调用判定')

    monkeypatch.setattr(mt, 'get_market_trend', fake)
    provider = mt.make_market_trend_provider(lambda: {'signal_auto_trade_trend_filter_enabled': False})
    assert asyncio.run(provider({'symbol': 'AAA'})) == 'neutral'
