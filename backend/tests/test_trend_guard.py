# tests/test_trend_guard.py
"""逆势开仓提示闸：池内币逆势检出、池外放行、neutral 放行、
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
    """settings 表全部隔离到临时库；静态列表配 BTC/ETH（SOL 在列表外）。"""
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
    """只带 markets 表，resolve_symbol_details 用（USDC 优先）。"""
    markets = {
        'BTC/USDC:USDC': {'symbol': 'BTC/USDC:USDC'},
        'ETH/USDT:USDT': {'symbol': 'ETH/USDT:USDT'},
        'SOL/USDT:USDT': {'symbol': 'SOL/USDT:USDT'},   # 池外币
    }


def _patch_trend(monkeypatch, mapping):
    """mapping: full_symbol → 'long' | 'short' | 'neutral'"""
    async def _fake(full_symbol):
        return mapping.get(full_symbol, 'neutral')
    monkeypatch.setattr(tg, '_trend_of', _fake)


def _run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ screen_entries
def test_screen_flags_against_trend(monkeypatch):
    # BTC 日线空头，做多 → 逆势；ETH 日线空头，做空 → 顺势
    _patch_trend(monkeypatch, {'BTC/USDC:USDC': 'short', 'ETH/USDT:USDT': 'short'})
    against = _run(tg.screen_entries(_FakeExchange(), [
        {'coin': 'BTC', 'side': 'buy'},
        {'coin': 'ETH', 'side': 'sell'},
    ]))
    assert [a['coin'] for a in against] == ['BTC']
    assert against[0]['side_label'] == '做多'
    assert against[0]['trend_label'] == '空头'


def test_screen_neutral_and_outside_scope_pass(monkeypatch):
    _patch_trend(monkeypatch, {'SOL/USDT:USDT': 'short'})  # 静态列表外就算逆势也不查
    against = _run(tg.screen_entries(_FakeExchange(), [
        {'coin': 'SOL', 'side': 'buy'},     # 列表外 → 放行
        {'coin': 'BTC', 'side': 'sell'},    # neutral → 放行
    ]))
    assert against == []


def test_screen_empty_static_list_disables_check(monkeypatch):
    # 静态列表为空 = 整体不检查
    settings = app_config.load_settings()
    settings['signal_scan_static_symbols'] = []
    app_config.save_settings(settings)
    _patch_trend(monkeypatch, {'BTC/USDC:USDC': 'short'})
    assert _run(tg.screen_entries(_FakeExchange(), [{'coin': 'BTC', 'side': 'buy'}])) == []


def test_screen_empty_when_in_cooldown(monkeypatch):
    _patch_trend(monkeypatch, {'BTC/USDC:USDC': 'short'})
    tc.open_cooldown('manual', 30)
    assert _run(tg.screen_entries(_FakeExchange(), [{'coin': 'BTC', 'side': 'buy'}])) == []
    tc.release_cooldown()


def test_screen_never_raises(monkeypatch):
    # 闸门异常一律放行：exchange 无 markets → resolve 返回 None → 不抛错
    _patch_trend(monkeypatch, {})
    assert _run(tg.screen_entries(object(), [{'coin': 'BTC', 'side': 'buy'}])) == []


# ------------------------------------------------------------------ note_confirmed
def test_note_confirmed_counts_and_triggers(monkeypatch):
    r1 = tg.note_confirmed(True)
    assert r1['streak'] == 1 and not r1['triggered']
    r2 = tg.note_confirmed(True)
    assert r2['streak'] == 2 and not r2['triggered']
    r3 = tg.note_confirmed(True)
    assert r3['triggered'] and r3['streak'] == 3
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


def test_triggered_cooldown_blocks_entries():
    tg.note_confirmed(True)
    tg.note_confirmed(True)
    tg.note_confirmed(True)
    # 冷静中 screen 直接放行空列表（让冷静闸去拒绝）
    assert _run(tg.screen_entries(_FakeExchange(), [{'coin': 'BTC', 'side': 'buy'}])) == []
    tc.release_cooldown()


# ------------------------------------------------------------------ 文案
def test_describe_and_warn_payload():
    items = tg._against_item('BTC', 'BTC/USDC:USDC', 'buy', 'short')
    text = tg.describe([items])
    assert 'BTC' in text and '空头' in text and '做多' in text
    payload = tg.warn_payload('req-1', [items])
    assert payload['request_id'] == 'req-1'
    assert payload['streak'] == 0 and payload['max'] == tg.DEFAULT_MAX_STREAK
