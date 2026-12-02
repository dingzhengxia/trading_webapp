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
import java.io.FileNotFoundException;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.HashMap;
import java.util.Map;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 交易终端 WebView 壳。
 *
 * 前端页面（JS/CSS/字体等静态资源）打包在 APK assets/web/ 里，通过自定义域
 * http://appassets.local 本地加载——打开应用不用重新下载前端，秒开。
 * API / WebSocket 等业务请求仍连交易服务器（前端 VITE_API_BASE 指定）。
 *
 * 服务器地址变了：改 frontend/.env.apk 的 VITE_API_BASE，重新 build:apk + 打包。
 */
public class MainActivity extends Activity {

    /** 本地域：只拦截这个 host 的请求，其余（API/WS）原样放行到网络 */
    private static final String LOCAL_HOST = "appassets.local";
    /** 服务器不可达时的兜底入口（服务器上部署的同一套前端） */
    private static final String REMOTE_URL = "http://43.167.206.29:8000/trading";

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

    /** 把 appassets.local 的请求映射到 assets/ 目录；其它 host 一律放行走网络 */
    private class LocalAssetWebViewClient extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri url = request.getUrl();
            if (!LOCAL_HOST.equals(url.getHost())) return null;   // API / WS 走真实网络
            String path = url.getPath();
            if (path == null || path.isEmpty() || path.endsWith("/")) path = (path == null ? "" : path) + "index.html";
            path = path.substring(1);                              // 去掉开头 '/'
            try {
                InputStream in = getAssets().open(path);
                return new WebResourceResponse(mimeOf(path), null, in);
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
