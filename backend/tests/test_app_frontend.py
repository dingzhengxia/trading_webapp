# backend/tests/test_app_frontend.py
"""APK 前端热更新端点测试：指纹 / 打包 / 指纹变化重新打包 / dist 缺失 404。"""
import os
import zipfile

import pytest
from fastapi import HTTPException

from app.api import app_frontend as af


@pytest.fixture
def dist(tmp_path, monkeypatch):
    """造一个最小 dist 并 patch 到临时目录。"""
    d = tmp_path / "frontend_dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    (d / "assets" / "a.js").write_text("console.log(1);", encoding="utf-8")
    monkeypatch.setattr(af, "_DIST_DIR", d)
    monkeypatch.setattr(af, "_zip_cache", {})
    return d


def test_version_and_package(dist):
    info = af.frontend_version()
    assert set(info) == {"version", "size"}
    assert isinstance(info["version"], str) and len(info["version"]) == 16
    zip_path = dist.parent / "frontend_package.zip"
    assert zip_path.is_file() and info["size"] == zip_path.stat().st_size
    with zipfile.ZipFile(zip_path) as zf:
        assert set(zf.namelist()) == {"index.html", "assets/a.js"}


def test_fingerprint_changes_and_package_regenerated(dist):
    v1 = af.frontend_version()["version"]
    zip_path = dist.parent / "frontend_package.zip"
    first_mtime = zip_path.stat().st_mtime_ns

    # 改内容（体积不同保证指纹变化）→ 重新打包
    (dist / "index.html").write_text("<html>v2 longer</html>", encoding="utf-8")
    v2 = af.frontend_version()["version"]
    assert v1 != v2
    assert zip_path.stat().st_mtime_ns > first_mtime


def test_same_fingerprint_reuses_cached_zip(dist):
    af.frontend_version()
    zip_path = dist.parent / "frontend_package.zip"
    m1 = zip_path.stat().st_mtime_ns
    af.frontend_version()
    assert zip_path.stat().st_mtime_ns == m1   # 指纹不变不重新打包


def test_missing_dist_raises_404(tmp_path, monkeypatch):
    monkeypatch.setattr(af, "_DIST_DIR", tmp_path / "nope")
    with pytest.raises(HTTPException) as exc:
        af.frontend_version()
    assert exc.value.status_code == 404


def test_download_endpoint_headers(dist):
    resp = af.frontend_download()
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.media_type == "application/zip"
