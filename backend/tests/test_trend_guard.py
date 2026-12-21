# tests/test_trend_guard.py
"""逆势开仓提示闸：市场趋势基准下的逆势检出、顺势/震荡放行、
确认计数（连续 3 次自动冷静）、顺势清零、冷静中跳过检查。
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import config as app_config  # noqa: E402
from app.core import database  # noqa: E402
from app.protection import trade_cooldown as tc  # noqa: E402
from app.protection import trend_guard as tg  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """settings 表全部隔离到临时库；静态列表配 BTC/ETH。"""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(database, "USER_SETTINGS_FILE", tmp_path / "u.json")
    monkeypatch.setattr(database, "COIN_LISTS_FILE", tmp_path / "c.json")
    database.init_db()
    monkeypatch.setattr(app_config, "_cached_settings", None)
    settings = app_config.load_settings()
    settings['signal_scan_static_symbols'] = ['BTC', 'ETH']
    app_config.save_settings(settings)
    yield
    monkeypatch.setattr(app_config, "_cached_settings", None)


class _FakeExchange:
    pass


def _market(trend='long', ratio=0.8, empty=False):
    return {'trend': trend, 'ratio': ratio, 'long_ratio': ratio if trend == 'long' else 0.0,
            'short_ratio': ratio if trend == 'short' else 0.0,
            'weights': {}, 'details': [], 'message': f'市场趋势：{trend}（{ratio:.0%}）',
            'empty': empty}


def _patch_market(monkeypatch, market):
    """screen_entries 内部通过 _market_trend_module 拿公用方法，直接打桩。"""

    async def fake(exchange=None, symbols=None):
        return market

    monkeypatch.setattr(tg, '_market_trend_module', lambda: fake)


def _run(coro):
    return asyncio.run(coro)


def _screen(monkeypatch, market, entries):
    _patch_market(monkeypatch, market)
    return _run(tg.screen_entries(_FakeExchange(), entries))


# ---------------------------------------------------------------- screen_entries
def test_screen_flags_against_market_trend(monkeypatch):
    # 市场多头：做空 BTC → 逆势；做多 ETH → 顺势
    result = _screen(monkeypatch, _market('long', 0.8), [
        {'coin': 'BTC', 'side': 'sell'},
        {'coin': 'ETH', 'side': 'buy'},
    ])
    assert [a['coin'] for a in result['against']] == ['BTC']
    assert result['against'][0]['side_label'] == '做空'
    assert result['against'][0]['trend_label'] == '市场多头'
    assert result['market']['trend'] == 'long'


def test_screen_checks_any_coin_not_only_static_list(monkeypatch):
    # 用户口径：所有开仓币都判断（不只静态列表内的币）
    result = _screen(monkeypatch, _market('short', 0.75),
                     [{'coin': 'SOL', 'side': 'buy'}, {'coin': 'AAVE', 'side': 'buy'}])
    assert [a['coin'] for a in result['against']] == ['SOL', 'AAVE']


def test_screen_neutral_market_passes(monkeypatch):
    result = _screen(monkeypatch, _market('neutral', 0.4),
                     [{'coin': 'BTC', 'side': 'buy'}, {'coin': 'SOL', 'side': 'sell'}])
    assert result['against'] == [] and result['market']['trend'] == 'neutral'


def test_screen_empty_static_list_disables_check(monkeypatch):
    settings = app_config.load_settings()
    settings['signal_scan_static_symbols'] = []
    app_config.save_settings(settings)
    result = _screen(monkeypatch, _market(empty=True), [{'coin': 'BTC', 'side': 'buy'}])
    assert result['against'] == []


def test_screen_empty_when_in_cooldown(monkeypatch):
    _patch_market(monkeypatch, _market('long'))

    async def must_not_call(exchange=None, symbols=None):
        raise AssertionError('冷静中不应调用市场趋势判定')

    monkeypatch.setattr(tg, '_market_trend_module', lambda: must_not_call)
    tc.open_cooldown('manual', 30)
    assert _run(tg.screen_entries(_FakeExchange(), [{'coin': 'BTC', 'side': 'buy'}])) == \
        {'against': [], 'market': None}
    tc.release_cooldown()


def test_screen_never_raises(monkeypatch):
    # 闸门异常一律放行
    async def broken(exchange=None, symbols=None):
        raise RuntimeError('boom')

    monkeypatch.setattr(tg, '_market_trend_module', lambda: broken)
    assert _run(tg.screen_entries(_FakeExchange(), [{'coin': 'BTC', 'side': 'buy'}])) == \
        {'against': [], 'market': None}


# ---------------------------------------------------------------- note_confirmed
def test_note_confirmed_counts_and_triggers():
    r1 = tg.note_confirmed(True)
    assert r1['streak'] == 1 and not r1['triggered']
    r2 = tg.note_confirmed(True)
    assert r2['streak'] == 2 and not r2['triggered']
    r3 = tg.note_confirmed(True)
    assert r3['streak'] == 3 and not r3['triggered']   # 第 3 次仍放行（用户口径：超过 3 次才触发）
    r4 = tg.note_confirmed(True)
    assert r4['triggered'] and r4['streak'] == 4
    # 触发后：冷静开关打开、计数清零
    settings = app_config.load_settings()
    assert bool(settings['trade_cooldown_enabled'])
    assert int(settings['trend_against_streak']) == 0
    assert settings['trade_cooldown_triggered_by'] == 'auto'


def test_note_confirmed_resets_on_aligned_open():
    tg.note_confirmed(True)
    r = tg.note_confirmed(False)  # 顺势开仓 → 清零
    assert r['streak'] == 0 and not r['triggered']
    # 清零后再两次不触发
    tg.note_confirmed(True)
    r2 = tg.note_confirmed(True)
    assert not r2['triggered']


def test_note_confirmed_neutral_open_also_resets():
    tg.note_confirmed(True)
    tg.note_confirmed(True)
    tg.note_confirmed(False)
    r = tg.note_confirmed(True)
    assert r['streak'] == 1 and not r['triggered']


def test_triggered_cooldown_blocks_entries(monkeypatch):
    for _ in range(tg.DEFAULT_MAX_STREAK + 1):   # 超过 3 次才触发
        tg.note_confirmed(True)
    # 冷静中 screen 直接放行空结果（让冷静闸去拒绝）
    assert _run(tg.screen_entries(_FakeExchange(), [{'coin': 'BTC', 'side': 'buy'}])) == \
        {'against': [], 'market': None}
    tc.release_cooldown()


# ---------------------------------------------------------------- 上限预判（2026-12-21）
def test_would_trigger_boundary():
    # 阈值 3：streak 0/1/2 时这次确认不触发；streak 3 时这次（第 4 次）触发
    assert not tg.would_trigger(0, 3)
    assert not tg.would_trigger(1, 3)
    assert not tg.would_trigger(2, 3)
    assert tg.would_trigger(3, 3)
    assert tg.would_trigger(4, 3)


def test_current_streak_reads_settings():
    settings = app_config.load_settings()
    settings['trend_against_streak'] = 3
    app_config.save_settings(settings)
    assert tg.current_streak() == 3
    # 非法值按 0 处理
    settings['trend_against_streak'] = 'bad'
    app_config.save_settings(settings)
    assert tg.current_streak() == 0


def test_would_trigger_at_limit_matches_note_confirmed():
    # 预判与真实计数一致：streak=threshold 时 note_confirmed(True) 确实触发
    settings = app_config.load_settings()
    settings['trend_against_streak'] = tg.DEFAULT_MAX_STREAK
    app_config.save_settings(settings)
    assert tg.would_trigger(tg.current_streak(), tg.max_streak(settings))
    assert tg.note_confirmed(True)['triggered']


# ---------------------------------------------------------------- 文案
def test_describe_and_warn_payload():
    items = [tg._against_item('BTC', 'sell', 'long')]
    market = _market('long', 0.8)
    text = tg.describe(items, market)
    assert 'BTC' in text and '做空' in text
    payload = tg.warn_payload('req-1', items, market)
    assert payload['request_id'] == 'req-1'
    assert payload['market_trend'] == 'long'
    assert payload['market_ratio'] == pytest.approx(0.8)
    assert payload['streak'] == 0 and payload['max'] == tg.DEFAULT_MAX_STREAK
