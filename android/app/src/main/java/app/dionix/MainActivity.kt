package app.dionix

import android.annotation.SuppressLint
import android.app.DownloadManager
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.webkit.JavascriptInterface
import android.webkit.URLUtil
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.WindowInsetsControllerCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.yausername.ffmpeg.FFmpeg
import java.io.File
import java.net.URLEncoder
import java.util.concurrent.Executors

/**
 * Thin Android shell: boots `dionix.server` via Chaquopy on loopback,
 * syncs White/Dark system bars, handles Share-Sheet links, and saves files to Downloads.
 */
class MainActivity : AppCompatActivity() {
    private lateinit var webView: WebView
    private val executor = Executors.newSingleThreadExecutor()

    @Volatile
    private var serverPort: Int? = null

    @Volatile
    private var pendingSharedUrl: String? = null

    private inner class AndroidBridge {
        @JavascriptInterface
        fun setTheme(dark: Boolean) {
            runOnUiThread { applySystemBars(dark) }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val systemDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        applySystemBars(systemDark)
        pendingSharedUrl = extractSharedUrl(intent)

        val splashBg = if (systemDark) "#070709" else "#f3f3f5"
        val splashFg = if (systemDark) "#fafafa" else "#0a0a0c"

        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            addJavascriptInterface(AndroidBridge(), "AndroidBridge")
            webViewClient = WebViewClient()
            setDownloadListener { url, _, contentDisposition, mimeType, _ ->
                saveToDownloads(url, contentDisposition, mimeType)
            }
            loadData(
                "<html><body style='margin:0;background:$splashBg;color:$splashFg;font-family:sans-serif;display:grid;place-items:center;height:100vh'><h3>Starting Dionix...</h3></body></html>",
                "text/html",
                "utf-8",
            )
        }
        setContentView(webView)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) webView.goBack() else finish()
            }
        })

        executor.execute {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
            }
            val outputDir = File(
                getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: filesDir,
                "dionix",
            ).apply { mkdirs() }

            // Unpack bundled ffmpeg/ffprobe shared libs so MP3/MP4 conversion works on-device.
            try {
                FFmpeg.getInstance().init(applicationContext)
            } catch (_: Throwable) {
                // Continue without transcoding if storage is full.
            }

            val configDir = File(filesDir, "config").apply { mkdirs() }
            val py = Python.getInstance()
            val environ = py.getModule("os").get("environ")
            environ?.callAttr("__setitem__", "DIONIX_ANDROID", "1")
            environ?.callAttr("__setitem__", "DIONIX_OUTPUT_DIR", outputDir.absolutePath)
            environ?.callAttr("__setitem__", "DIONIX_CONFIG_DIR", configDir.absolutePath)

            val ffmpegLib = File(applicationInfo.nativeLibraryDir, "libffmpeg.so")
            val ffmpegUsrLib = File(noBackupFilesDir, "youtubedl-android/packages/ffmpeg/usr/lib")
            if (ffmpegLib.exists()) {
                environ?.callAttr("__setitem__", "DIONIX_FFMPEG", ffmpegLib.absolutePath)
                if (ffmpegUsrLib.exists()) {
                    val prevLd = System.getenv("LD_LIBRARY_PATH").orEmpty()
                    val nextLd = if (prevLd.isEmpty()) ffmpegUsrLib.absolutePath else "${ffmpegUsrLib.absolutePath}:$prevLd"
                    environ?.callAttr("__setitem__", "LD_LIBRARY_PATH", nextLd)
                }
            }

            val port = py.getModule("dionix.server")
                .callAttr("start_embedded", outputDir.absolutePath, "127.0.0.1", 8765)
                .toInt()
            serverPort = port

            runOnUiThread {
                webView.loadUrl(buildAppUrl(port, pendingSharedUrl))
                pendingSharedUrl = null
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val shared = extractSharedUrl(intent) ?: return
        val port = serverPort
        if (port != null) {
            webView.loadUrl(buildAppUrl(port, shared))
        } else {
            pendingSharedUrl = shared
        }
    }

    private fun extractSharedUrl(intent: Intent?): String? {
        if (intent?.action != Intent.ACTION_SEND) return null
        val text = intent.getStringExtra(Intent.EXTRA_TEXT)?.trim() ?: return null
        val match = Regex("https?://\\S+").find(text)
        return match?.value ?: text.takeIf { it.startsWith("http") }
    }

    private fun buildAppUrl(port: Int, sharedUrl: String?): String {
        if (sharedUrl.isNullOrBlank()) return "http://127.0.0.1:$port"
        val encoded = URLEncoder.encode(sharedUrl, "UTF-8")
        return "http://127.0.0.1:$port/?shared_url=$encoded"
    }

    private fun applySystemBars(dark: Boolean) {
        val barColor = Color.parseColor(if (dark) "#070709" else "#f3f3f5")
        window.statusBarColor = barColor
        window.navigationBarColor = barColor
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !dark
            isAppearanceLightNavigationBars = !dark
        }
    }

    private fun saveToDownloads(url: String, contentDisposition: String?, mimeType: String?) {
        val filename = URLUtil.guessFileName(url, contentDisposition, mimeType)
        val request = DownloadManager.Request(Uri.parse(url)).apply {
            setTitle(filename)
            setDescription("Saved by Dionix")
            setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "Dionix/$filename")
        }
        val dm = getSystemService(DOWNLOAD_SERVICE) as DownloadManager
        dm.enqueue(request)
        Toast.makeText(this, "Saving $filename to Downloads/Dionix", Toast.LENGTH_SHORT).show()
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }
}
