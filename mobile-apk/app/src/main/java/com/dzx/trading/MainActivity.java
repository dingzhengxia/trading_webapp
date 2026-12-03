package com.dzx.trading;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.database.Cursor;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.view.KeyEvent;
import android.view.View;
import android.widget.Toast;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ProgressBar;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 交易终端 WebView 壳。
 *
 * 前端页面（JS/CSS/字体等静态资源）的加载优先级（2026-12-03 热更新机制）：
 * 1. 内部存储缓存目录（webcache/）——上次热更下载的新版前端，零网络延迟；
 * 2. APK assets/web/——内置兜底（首次安装 / 热更失败时）；
 * 3. 远程服务器页面——本地缓存与内置资源都不可用时。
 *
 * 启动后后台静默检查服务器前端版本指纹，有新版自动下载整包 zip 解压到
 * 缓存目录，下次启动生效——改前端只需服务器重新部署，不用重新打包 APK。
 * APK 自身仍走 GitHub Release 更新（改原生代码 / 图标时才需要）。
 *
 * API / WebSocket 等业务请求仍连交易服务器（前端 VITE_API_BASE 指定）。
 */
public class MainActivity extends Activity {

    /** 本地域：只拦截这个 host 的请求，其余（API/WS）原样放行到网络 */
    private static final String LOCAL_HOST = "appassets.local";
    /** 服务器地址（热更检查/下载与此处 REMOTE_URL 保持同一来源） */
    private static final String SERVER_BASE = "http://43.167.206.29:8000";
    /** 服务器不可达时的兜底入口（服务器上部署的同一套前端） */
    private static final String REMOTE_URL = SERVER_BASE + "/trading";
    /** 前端热更：版本指纹与整包 zip 端点（见 backend/app/api/app_frontend.py） */
    private static final String FE_VERSION_URL = SERVER_BASE + "/api/app-frontend/version";
    private static final String FE_DOWNLOAD_URL = SERVER_BASE + "/api/app-frontend/download";
    /** 热更缓存目录（files/webcache/）与版本记录文件（files/webcache_version.txt） */
    private static final String FE_CACHE_DIR = "webcache";
    private static final String FE_VERSION_FILE = "webcache_version.txt";

    private WebView webView;
    private ProgressBar progressBar;

    @Override
    @SuppressLint("SetJavaScriptEnabled")
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        webView = new WebView(this);
        progressBar = new ProgressBar(this);
        progressBar.setLayoutParams(new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT));
        progressBar.setVisibility(View.GONE);
        root.addView(webView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        root.addView(progressBar);
        setContentView(root);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setBuiltInZoomControls(false);
        // 本地域是 http（非 https），页面连 ws:// 与 http:// 服务器不触发混合内容拦截
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);

        webView.setWebViewClient(new LocalAssetWebViewClient());
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progressBar.setVisibility(newProgress == 100 ? View.GONE : View.VISIBLE);
                progressBar.setProgress(newProgress);
            }
        });

        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState);
        } else {
            webView.loadUrl(hasBundledAssets() ? "http://" + LOCAL_HOST + "/web/index.html" : REMOTE_URL);
        }

        scheduleUpdateCheck();
        scheduleFrontendSync();
    }

    // ============ 自动更新：检查 GitHub 最新 Release，下载 APK 并拉起安装 ============

    private static final String UPDATE_API =
            "https://api.github.com/repos/dingzhengxia/trading_webapp/releases/latest";
    private static final String UPDATE_PAGE =
            "https://github.com/dingzhengxia/trading_webapp/releases/latest";
    // workflow 固定上传的 APK 文件名（trading-terminal.apk），配合 tag 可拼出下载地址
    private static final String APK_NAME = "trading-terminal.apk";

    private void scheduleUpdateCheck() {
        new Thread(() -> {
            try {
                String[] latest = fetchLatestRelease();   // {tag, apkUrl}
                if (latest == null) return;
                if (compareVersions(latest[0], BuildConfig.VERSION_NAME) <= 0) return;  // 已是最新
                runOnUiThread(() -> showUpdateDialog(latest[0], latest[1]));
            } catch (Exception ignored) {
                // 检查失败静默忽略：网络不通 / GitHub 不可达都不影响正常使用
            }
        }, "update-check").start();
    }

    /** 返回 {tag, apkUrl}，拿不到返回 null。
     *  首选网页端点（releases/latest 302 到 /tag/vX.Y，无 API 限流），
     *  失败再回退 api.github.com（匿名每小时 60 次，极易 403 被限流）。 */
    private String[] fetchLatestRelease() throws Exception {
        try {
            String tag = fetchTagViaRedirect();
            if (tag != null) {
                return new String[]{tag, UPDATE_PAGE.replace("/releases/latest", "")
                        + "/releases/download/" + tag + "/" + APK_NAME};
            }
        } catch (Exception ignored) {
        }
        HttpURLConnection conn = (HttpURLConnection) new URL(UPDATE_API).openConnection();
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(8000);
        conn.setRequestProperty("Accept", "application/vnd.github+json");
        conn.setRequestProperty("User-Agent", "trading-terminal-app");
        if (conn.getResponseCode() != 200) return null;
        JSONObject obj = new JSONObject(readAll(conn.getInputStream()));
        String tag = obj.optString("tag_name", "");
        JSONArray assets = obj.optJSONArray("assets");
        String apkUrl = null;
        for (int i = 0; assets != null && i < assets.length(); i++) {
            JSONObject a = assets.getJSONObject(i);
            if (a.optString("name", "").endsWith(".apk")) {
                apkUrl = a.optString("browser_download_url", null);
                break;
            }
        }
        if (tag.isEmpty() || apkUrl == null) return null;
        return new String[]{tag, apkUrl};
    }

    /** 通过 releases/latest 的 302 Location 解析最新 tag（如 v1.6）；拿不到返回 null */
    private String fetchTagViaRedirect() throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(UPDATE_PAGE).openConnection();
        conn.setInstanceFollowRedirects(false);   // 只取第一跳的 Location
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(8000);
        conn.setRequestProperty("User-Agent", "trading-terminal-app");
        int code = conn.getResponseCode();
        if (code != 302 && code != 301) return null;
        String loc = conn.getHeaderField("Location");
        if (loc == null) return null;
        int i = loc.lastIndexOf("/tag/");
        if (i < 0) return null;
        String tag = loc.substring(i + 5).trim();
        return tag.matches("v[0-9][0-9.]*") ? tag : null;
    }

    private static String readAll(InputStream in) throws IOException {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        in.close();
        return out.toString("UTF-8");
    }

    /** 比较版本号（v1.2 vs 1.2），>0 表示 remote 更新 */
    private static int compareVersions(String remoteTag, String localVersion) {
        String[] r = remoteTag.replaceFirst("^v", "").split("\\.");
        String[] l = localVersion.split("\\.");
        for (int i = 0; i < Math.max(r.length, l.length); i++) {
            int a = i < r.length ? Integer.parseInt(r[i].trim()) : 0;
            int b = i < l.length ? Integer.parseInt(l[i].trim()) : 0;
            if (a != b) return a - b;
        }
        return 0;
    }

    private void showUpdateDialog(String tag, String apkUrl) {
        new AlertDialog.Builder(this)
                .setTitle("发现新版本 " + tag)
                .setMessage("当前版本 " + BuildConfig.VERSION_NAME + "，是否立即下载并安装新版本？\n（从 GitHub 下载，国内网络可能较慢）")
                .setPositiveButton("立即更新", (d, w) -> downloadAndInstall(apkUrl))
                .setNegativeButton("暂不", null)
                .show();
    }

    private void downloadAndInstall(String apkUrl) {
        Toast.makeText(this, "开始下载新版本，完成后自动拉起安装", Toast.LENGTH_LONG).show();
        new Thread(() -> {
            try {
                DownloadManager dm = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
                DownloadManager.Request req = new DownloadManager.Request(Uri.parse(apkUrl));
                req.setTitle("交易终端更新包");
                req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "trading-terminal-update.apk");
                long id = dm.enqueue(req);
                for (int i = 0; i < 600; i++) {          // 轮询等待完成，最多 10 分钟
                    Thread.sleep(1000);
                    Cursor c = dm.query(new DownloadManager.Query().setFilterById(id));
                    int status = DownloadManager.STATUS_FAILED;
                    if (c != null) {
                        if (c.moveToFirst()) status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS));
                        c.close();
                    }
                    if (status == DownloadManager.STATUS_SUCCESSFUL) {
                        openInstaller(dm.getUriForDownloadedFile(id));
                        return;
                    }
                    if (status == DownloadManager.STATUS_FAILED) break;
                }
                toastOnUiThread("下载未完成，请稍后重试或到项目 Releases 页手动下载");
            } catch (Exception e) {
                toastOnUiThread("自动更新失败：" + e.getMessage());
            }
        }, "update-download").start();
    }

    // ============ 前端热更新：对比服务器指纹，静默下载整包到本地缓存 ============
    // 平时永远本地加载（零网络延迟）；改前端只需服务器重新部署，App 下次启动生效。

    private void scheduleFrontendSync() {
        new Thread(() -> {
            try {
                String local = readLocalFeVersion();
                JSONObject v = fetchJson(FE_VERSION_URL);
                String remote = v == null ? "" : v.optString("version", "");
                if (remote.isEmpty()) return;
                if (remote.equals(local)) return;   // 已是最新
                downloadAndApplyFrontend(remote);
            } catch (Exception ignored) {
                // 热更检查失败静默忽略：服务器不可达 / 非新部署都不影响正常使用
            }
        }, "frontend-sync").start();
    }

    private JSONObject fetchJson(String urlStr) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(8000);
        conn.setRequestProperty("User-Agent", "trading-terminal-app");
        if (conn.getResponseCode() != 200) return null;
        return new JSONObject(readAll(conn.getInputStream()));
    }

    private String readLocalFeVersion() {
        try (FileInputStream in = openFileInput(FE_VERSION_FILE)) {
            return readAll(in).trim();
        } catch (IOException e) {
            return "";   // 尚无热更记录 → 首次必然下载
        }
    }

    private void writeLocalFeVersion(String version) throws IOException {
        try (FileOutputStream out = openFileOutput(FE_VERSION_FILE, MODE_PRIVATE)) {
            out.write(version.getBytes("UTF-8"));
        }
    }

    /** 下载 zip → 校验解压（防 zip slip）→ 原子替换缓存目录 → 记录版本。下次启动生效。 */
    private void downloadAndApplyFrontend(String version) throws Exception {
        File zipFile = new File(getCacheDir(), "frontend_update.zip");
        HttpURLConnection conn = (HttpURLConnection) new URL(FE_DOWNLOAD_URL).openConnection();
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(15000);
        conn.setRequestProperty("User-Agent", "trading-terminal-app");
        if (conn.getResponseCode() != 200) throw new IOException("下载失败 HTTP " + conn.getResponseCode());
        try (InputStream in = conn.getInputStream(); FileOutputStream out = new FileOutputStream(zipFile)) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        } finally {
            conn.disconnect();
        }

        // 解压到临时目录并校验完整性，成功后才替换旧目录（失败不留半成品）
        File newDir = new File(getFilesDir(), FE_CACHE_DIR + "_new");
        deleteRecursive(newDir);
        unzip(zipFile, newDir);
        if (!new File(newDir, "index.html").isFile()) {
            throw new IOException("前端包缺少 index.html");
        }

        File cacheDir = new File(getFilesDir(), FE_CACHE_DIR);
        File backup = new File(getFilesDir(), FE_CACHE_DIR + "_old");
        deleteRecursive(backup);
        if (cacheDir.exists() && !cacheDir.renameTo(backup)) throw new IOException("替换缓存目录失败");
        if (!newDir.renameTo(cacheDir)) throw new IOException("启用新缓存目录失败");
        deleteRecursive(backup);
        zipFile.delete();
        writeLocalFeVersion(version);
        toastOnUiThread("前端资源已更新，下次启动生效");
    }

    /** 安全解压：跳过绝对路径 / 路径穿越（zip slip）条目 */
    private static void unzip(File zipFile, File targetDir) throws IOException {
        String base = targetDir.getCanonicalPath() + File.separator;
        try (ZipInputStream zin = new ZipInputStream(new FileInputStream(zipFile))) {
            ZipEntry entry;
            while ((entry = zin.getNextEntry()) != null) {
                String name = entry.getName();
                if (name.contains("..") || name.startsWith("/") || name.contains("\\")) continue;
                File out = new File(targetDir, name);
                if (!out.getCanonicalPath().startsWith(base)) continue;
                if (entry.isDirectory()) {
                    out.mkdirs();
                    continue;
                }
                out.getParentFile().mkdirs();
                try (FileOutputStream out2 = new FileOutputStream(out)) {
                    byte[] buf = new byte[8192];
                    int n;
                    while ((n = zin.read(buf)) > 0) out2.write(buf, 0, n);
                }
            }
        }
    }

    private static void deleteRecursive(File dir) {
        File[] children = dir.listFiles();
        if (children != null) {
            for (File c : children) {
                if (c.isDirectory()) deleteRecursive(c);
                else c.delete();
            }
        }
        dir.delete();
    }

    private void openInstaller(Uri apkUri) {
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setDataAndType(apkUri, "application/vnd.android.package-archive");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        startActivity(intent);
    }

    private void toastOnUiThread(String msg) {
        runOnUiThread(() -> Toast.makeText(this, msg, Toast.LENGTH_LONG).show());
    }

    /** assets/web/index.html 是否存在（旧 APK 或没打进前端产物时回退远程） */
    private boolean hasBundledAssets() {
        try (InputStream in = getAssets().open("web/index.html")) {
            return true;
        } catch (IOException e) {
            return false;
        }
    }

    private static final Map<String, String> MIME;
    static {
        MIME = new HashMap<>();
        MIME.put("html", "text/html");
        MIME.put("js", "application/javascript");
        MIME.put("mjs", "application/javascript");
        MIME.put("css", "text/css");
        MIME.put("json", "application/json");
        MIME.put("map", "application/json");
        MIME.put("png", "image/png");
        MIME.put("jpg", "image/jpeg");
        MIME.put("jpeg", "image/jpeg");
        MIME.put("gif", "image/gif");
        MIME.put("svg", "image/svg+xml");
        MIME.put("ico", "image/x-icon");
        MIME.put("woff", "font/woff");
        MIME.put("woff2", "font/woff2");
        MIME.put("ttf", "font/ttf");
        MIME.put("webp", "image/webp");
    }

    private static String mimeOf(String path) {
        int dot = path.lastIndexOf('.');
        String ext = dot >= 0 ? path.substring(dot + 1).toLowerCase() : "";
        String mime = MIME.get(ext);
        return mime != null ? mime : "application/octet-stream";
    }

    /** 把 appassets.local 的请求映射到热更缓存目录 → assets 兜底；其它 host 一律放行走网络 */
    private class LocalAssetWebViewClient extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri url = request.getUrl();
            if (!LOCAL_HOST.equals(url.getHost())) return null;   // API / WS 走真实网络
            String path = url.getPath();
            if (path == null || path.isEmpty() || path.endsWith("/")) path = (path == null ? "" : path) + "index.html";
            // 统一相对路径：URL 里的 /web/ 前缀对应 assets 的 web/ 目录；
            // 缓存目录里直接是 dist 相对路径（index.html、assets/xxx.js），没有 web/ 前缀
            String relPath = path.startsWith("/web/") ? path.substring(5) : path.substring(1);
            try {
                // 1. 热更缓存目录优先（上次下载的新版前端）
                File cached = new File(getFilesDir(), FE_CACHE_DIR + "/" + relPath);
                if (cached.isFile() && cached.length() > 0) {
                    return new WebResourceResponse(mimeOf(relPath), null, new FileInputStream(cached));
                }
                // 2. APK 内置 assets 兜底
                InputStream in = getAssets().open("web/" + relPath);
                return new WebResourceResponse(mimeOf(relPath), null, in);
            } catch (FileNotFoundException e) {
                return new WebResourceResponse("text/plain", "utf-8",
                        new ByteArrayInputStream("404 not found".getBytes()));
            } catch (IOException e) {
                return null;
            }
        }

        /** 首页加载失败（本地资源缺失）时回退远程入口 */
        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, android.webkit.WebResourceError error) {
            if (request.isForMainFrame() && LOCAL_HOST.equals(request.getUrl().getHost())) {
                webView.loadUrl(REMOTE_URL);
            }
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        webView.saveState(outState);
    }

    /** 返回键 = 网页后退；退无可退再退出应用。 */
    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK && webView.canGoBack()) {
            webView.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onPause() {
        super.onPause();
        webView.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        webView.onResume();
    }

    @Override
    protected void onDestroy() {
        webView.destroy();
        super.onDestroy();
    }
}
