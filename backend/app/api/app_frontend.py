# backend/app/api/app_frontend.py
"""APK 前端热更新端点（2026-12-03）。

背景：APK 把前端产物打进 assets 本地加载（秒开、离线可用），代价是
改一个前端文件就要重新打包发布 APK。本模块提供「整包热更新」服务端：

- GET /api/app-frontend/version  → {"version": <指纹>, "size": <字节>}
  指纹 = frontend_dist_apk 全部文件的 (相对路径, size, mtime_ns) 组合哈希。
  deploy.sh 重建容器后 dist 变化 → 指纹自动变化，无需手动维护版本号。

⚠️ 必须供 apk 模式构建（Dockerfile 的 npm run build:apk-hot）：hash 路由 +
.env.apk 的绝对 API 地址。网页版 dist（history 路由 + 相对 API）在 APK
本地域名 appassets.local 下会路由错乱、API 全废（2026-12-03 线上事故）。
- GET /api/app-frontend/download → 前端整包 zip（按 dist 相对路径打包）

zip 首次请求时生成并缓存到 dist 同级目录，指纹不变则复用。

无鉴权（不走 verify_api_key）：包内容就是公开发给浏览器的静态产物，
与直接访问服务器 /assets 无任何差异，加鉴权只会让 App 端多存一份密钥。

App 端（MainActivity.scheduleFrontendSync）：启动后后台对比版本 → 静默
下载 → 校验解压（防 zip slip）→ 原子替换缓存目录 → 下次启动生效。
"""
import hashlib
import threading
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from loguru import logger

router = APIRouter(prefix="/api/app-frontend", tags=["AppFrontend"])

# APK 热更专用包：backend/app/frontend_dist_apk（apk 模式构建，不能用网页版）
_DIST_DIR = Path(__file__).resolve().parent.parent / "frontend_dist_apk"

_LOCK = threading.Lock()
# {"version": 指纹, "path": zip 绝对路径} —— 进程内缓存，指纹变了重新打包
_zip_cache: dict = {}


def _fingerprint(dist: Path) -> str:
    """dist 全量文件的 (relpath, size, mtime_ns) 组合哈希，取 16 位十六进制。"""
    h = hashlib.sha256()
    for p in sorted(dist.rglob("*")):
        if p.is_file():
            st = p.stat()
            h.update(str(p.relative_to(dist)).encode("utf-8"))
            h.update(str(st.st_size).encode())
            h.update(str(st.st_mtime_ns).encode())
    return h.hexdigest()[:16]


def _ensure_package(dist: Path, version: str) -> Path:
    """确保 dist 对应当前指纹的 zip 存在（原子写入，指纹复用缓存）。"""
    zip_path = dist.parent / "frontend_package.zip"
    with _LOCK:
        if _zip_cache.get("version") == version and zip_path.exists():
            return zip_path
        tmp = zip_path.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(dist.rglob("*")):
                if p.is_file():
                    zf.write(p, p.relative_to(dist).as_posix())
        tmp.replace(zip_path)
        _zip_cache["version"] = version
        logger.info("📦 [AppFrontend] 前端热更包已生成: {} (version={})", zip_path, version)
        return zip_path


@router.get("/version")
def frontend_version():
    dist = _DIST_DIR
    if not dist.is_dir():
        raise HTTPException(status_code=404, detail="frontend_dist_apk 不存在（未构建 apk 模式前端）")
    try:
        version = _fingerprint(dist)
        zip_path = _ensure_package(dist, version)
    except Exception as e:
        logger.error("📦 [AppFrontend] 版本/打包失败: {}", e)
        raise HTTPException(status_code=500, detail=f"前端包生成失败: {e}")
    return {"version": version, "size": zip_path.stat().st_size}


@router.get("/download")
def frontend_download():
    dist = _DIST_DIR
    if not dist.is_dir():
        raise HTTPException(status_code=404, detail="frontend_dist_apk 不存在")
    try:
        zip_path = _ensure_package(dist, _fingerprint(dist))
    except Exception as e:
        logger.error("📦 [AppFrontend] 打包失败: {}", e)
        raise HTTPException(status_code=500, detail=f"前端包生成失败: {e}")
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename="frontend.zip",
        headers={"Cache-Control": "no-store"},   # 内容随时可变，禁止中间缓存
    )
