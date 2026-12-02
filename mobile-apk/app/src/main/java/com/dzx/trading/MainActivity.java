package com.dzx.trading;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.net.Uri;
import android.os.Bundle;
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
import java.util.HashMap;
import java.util.Map;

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
