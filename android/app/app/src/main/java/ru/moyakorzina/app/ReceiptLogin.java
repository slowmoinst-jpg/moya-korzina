package ru.moyakorzina.app;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

public final class ReceiptLogin extends Activity {
    private static final String TAG = "ReceiptLogin";
    private final Handler handler = new Handler();
    private WebView web;
    private LinearLayout panel;
    private TextView statusText;
    private Button checkBtn;
    private String owner;
    private String lastScreen = "";
    private boolean isolated, sawLogin, sawEmail, checking, explained, leftForExternal, done;

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        owner = getIntent().getStringExtra("owner");
        if (owner == null || !owner.matches("[0-9]{10,15}")) { finish(); return; }
        if (!ReceiptSync.bound(this, owner)) ReceiptSync.logout(this);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setFitsSystemWindows(true);
        root.setBackgroundColor(Color.WHITE);

        web = new WebView(this);
        isolated = ReceiptSync.prepare(web, owner);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request == null ? null : request.getUrl();
                String scheme = uri == null ? "" : String.valueOf(uri.getScheme());
                if ("mailto".equalsIgnoreCase(scheme)) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); } catch (Exception ignored) {}
                    return true;
                }
                return false;
            }

            @Override public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                Log.w(TAG, "WebView renderer gone during FNS login, recreating");
                if (isFinishing() || isDestroyed()) return true;
                recreate();
                return true;
            }
        });
        root.addView(web, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(12), dp(8), dp(12), dp(10));
        panel.setBackgroundColor(0xFFF3F4F6);

        statusText = new TextView(this);
        statusText.setTextSize(14f);
        statusText.setTextColor(0xFF111214);
        statusText.setText("Войдите в кабинет ФНС — вернёмся в приложение автоматически");
        panel.addView(statusText);

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(0, dp(6), 0, 0);

        Button backBtn = new Button(this);
        backBtn.setText("← В приложение");
        backBtn.setTextSize(13f);
        backBtn.setOnClickListener(v -> finish());
        row.addView(backBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        checkBtn = new Button(this);
        checkBtn.setText("Проверить вход");
        checkBtn.setTextSize(13f);
        checkBtn.setOnClickListener(v -> {
            if (done || web == null) return;
            statusText.setText("Проверяем подтверждение и вход в кабинет…");
            web.loadUrl(ReceiptSync.ORIGIN + "/");
        });
        row.addView(checkBtn, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        panel.addView(row);
        root.addView(panel, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        setContentView(root);

        web.loadUrl(ReceiptSync.ORIGIN + "/");
        handler.post(poll);
    }

    @Override protected void onPause() {
        super.onPause();
        handler.removeCallbacks(poll);
        if (!isFinishing() && !done) leftForExternal = true;
    }

    @Override protected void onResume() {
        super.onResume();
        if (done || web == null) return;
        if (leftForExternal) {
            leftForExternal = false;
            // После подтверждения e-mail в почтовом приложении обновляем кабинет ФНС,
            // но не сбрасываем экран ввода кода из СМС, если пользователь смотрел СМС.
            if (sawEmail || (sawLogin && !"login".equals(lastScreen))) {
                statusText.setText("Проверяем подтверждение почты и вход в ФНС…");
                web.loadUrl(ReceiptSync.ORIGIN + "/");
            }
        }
        handler.removeCallbacks(poll);
        handler.postDelayed(poll, 400);
    }

    private final Runnable poll = new Runnable() {
        @Override public void run() {
            if (isFinishing() || isDestroyed() || done) return;
            handler.postDelayed(this, 600);
            if (checking || !ReceiptSync.official(web.getUrl())) return;
            web.evaluateJavascript(ReceiptSync.SCREEN, value -> {
                if (isFinishing() || isDestroyed() || done || checking || !ReceiptSync.official(web.getUrl())) return;
                String screen = value == null ? "" : value.replace("\"", "").trim();
                lastScreen = screen;
                if ("login".equals(screen)) {
                    sawLogin = true;
                    statusText.setText("Войдите по номеру телефона — вернёмся автоматически");
                    return;
                }
                if ("email".equals(screen)) {
                    sawEmail = true;
                    statusText.setText("Подтвердите почту и вернитесь сюда — проверим автоматически");
                    return;
                }
                if (!"receipts".equals(screen)) return;
                if (!isolated && !sawLogin && !sawEmail && !owner.equals(ReceiptSync.prefs(ReceiptLogin.this).getString("legacyOwner", ""))) {
                    if (!explained) Toast.makeText(ReceiptLogin.this,
                        "Выйдите из кабинета ФНС и войдите своим номером, чтобы связать его с этой корзиной.", Toast.LENGTH_LONG).show();
                    explained = true;
                    return;
                }
                checking = true;
                ReceiptSync.account(ReceiptLogin.this, (current, session) -> {
                    if (isFinishing() || isDestroyed()) return;
                    if (owner.equals(current)) {
                        done = true;
                        CookieManager.getInstance().flush();
                        ReceiptSync.connect(ReceiptLogin.this, owner, isolated);
                        panel.setBackgroundColor(0xFFE8F5EC);
                        statusText.setTextColor(0xFF17703A);
                        statusText.setText("✓ Кабинет ФНС подключён — загружаем чеки в фоне");
                        checkBtn.setVisibility(View.GONE);
                        Toast.makeText(ReceiptLogin.this, "✓ ФНС подключён", Toast.LENGTH_SHORT).show();
                        handler.removeCallbacks(poll);
                        handler.postDelayed(ReceiptLogin.this::finish, 800);
                    } else checking = false;
                });
            });
        }
    };

    @Override public void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        if (web != null) web.destroy();
        super.onDestroy();
    }
}
