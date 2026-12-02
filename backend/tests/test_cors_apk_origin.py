"""回归：CORS 必须无条件安装（不随 IS_DOCKER 分支缺席）。

背景（2026-12-02）：APK 内置包的前端从本地域 http://appassets.local 加载，
对交易服务器是**跨域**请求；服务器以 Docker 模式托管前端时曾把 CORSMiddleware
放在 else 分支里导致 CORS 头缺失，WebView 拦截响应——用户表现为
「访问密钥验证失败，请检查后重试」（密钥本身没错）。
本文件锁定：任意 Origin 的预检与真实请求都必须拿到 CORS 头。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import config as app_config
from app.core import database

TEST_KEY = "offline-test-access-key"
APK_ORIGIN = "http://appassets.local"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setitem(app_config.DEFAULT_CONFIG, "app_access_key", TEST_KEY)
    database.init_db()
    app_config._cached_settings = None

    from app.main import app

    yield TestClient(app)

    app_config._cached_settings = None


def test_preflight_from_apk_origin_allowed(client: TestClient):
    """APK 页面带自定义头的跨域请求先发 OPTIONS 预检，必须 200 且放行该 Origin。"""
    resp = client.options(
        "/api/settings",
        headers={
            "Origin": APK_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-api-key, content-type",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("access-control-allow-origin") == "*"
    allow_headers = resp.headers.get("access-control-allow-headers", "")
    assert "x-api-key" in allow_headers.lower()


def test_real_request_from_apk_origin_has_cors_headers(client: TestClient):
    """带 Origin + X-API-KEY 的真实请求：200 且响应带 allow-origin。"""
    resp = client.get(
        "/api/status",
        headers={"Origin": APK_ORIGIN, "X-API-KEY": TEST_KEY},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers.get("access-control-allow-origin") == "*"


def test_wrong_key_still_403_with_cors_headers(client: TestClient):
    """密钥错误仍然 403（拒绝与 CORS 正交）：前端能读到 403 才能正确提示重试。"""
    resp = client.get(
        "/api/status",
        headers={"Origin": APK_ORIGIN, "X-API-KEY": "wrong-key"},
    )
    assert resp.status_code == 403
    assert resp.headers.get("access-control-allow-origin") == "*"
