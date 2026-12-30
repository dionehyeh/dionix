package app.dionix

import android.Manifest
import android.annotation.SuppressLint
import android.app.DownloadManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.provider.Settings
import android.webkit.JavascriptInterface
import android.webkit.URLUtil
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.WindowInsetsControllerCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.yausername.ffmpeg.FFmpeg
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLDecoder
import java.net.URLEncoder
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Thin Android shell: boots `dionix.server` via Chaquopy on loopback,
 * syncs soft White/Dark bars, posts live download progress notifications,
 * saves files via MediaStore, and handles in-app GitHub APK updates.
 */
class MainActivity : AppCompatActivity() {
    companion object {
        private const val CHANNEL_ID = "dionix_downloads"
        private const val NOTIF_DOWNLOAD_ID = 4101
        private const val NOTIF_UPDATE_ID = 4102
        private const val REQ_NOTIF = 1001
    }

    private lateinit var webView: WebView
    private val executor = Executors.newSingleThreadExecutor()
    private val notifExecutor = Executors.newSingleThreadExecutor()
    private val updateExecutor = Executors.newSingleThreadExecutor()
    private val polling = AtomicBoolean(false)

    @Volatile
    private var serverPort: Int? = null

    @Volatile
    private var appOutputDir: File? = null

    @Volatile
    private var pendingSharedUrl: String? = null

    private inner class AndroidBridge {
        @JavascriptInterface
        fun setTheme(dark: Boolean) {
            runOnUiThread { applySystemBars(dark) }
        }

        @JavascriptInterface
        fun getDeviceAbi(): String {
            return Build.SUPPORTED_ABIS.firstOrNull { it == "arm64-v8a" || it == "armeabi-v7a" }
                ?: Build.SUPPORTED_ABIS.firstOrNull().orEmpty()
        }

        @JavascriptInterface
        fun requestNotificationPermission() {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                if (ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    runOnUiThread {
                        ActivityCompat.requestPermissions(
                            this@MainActivity,
                            arrayOf(Manifest.permission.POST_NOTIFICATIONS),
                            REQ_NOTIF,
                        )
                    }
                }
            }
        }

        @JavascriptInterface
        fun onJobStarted() {
            startProgressPolling()
        }

        @JavascriptInterface
        fun downloadAndInstallUpdate(url: String, filename: String) {
            if (!url.startsWith("https://")) {
                runOnUiThread {
                    Toast.makeText(this@MainActivity, "Invalid update URL.", Toast.LENGTH_SHORT).show()
                }
                return
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !packageManager.canRequestPackageInstalls()) {
                runOnUiThread {
                    Toast.makeText(this@MainActivity, "Allow 'Install unknown apps' for Dionix, then tap Update again.", Toast.LENGTH_LONG).show()
                    val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName"))
                    startActivity(intent)
                }
                return
            }
            val safeName = filename.replace(Regex("[^A-Za-z0-9._-]"), "_").ifBlank { "dionix-update.apk" }
            downloadApkUpdate(url, safeName)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        createNotificationChannel()

        val systemDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        applySystemBars(systemDark)
        pendingSharedUrl = extractSharedUrl(intent)

        val splashBg = if (systemDark) "#11100e" else "#faf3ea"
        val splashFg = if (systemDark) "#f5efe6" else "#1a1714"
        val splashMuted = if (systemDark) "#9c9286" else "#786d62"

        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            setBackgroundColor(Color.parseColor(splashBg))
            addJavascriptInterface(AndroidBridge(), "AndroidBridge")
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    if (url != null && url.startsWith("http://127.0.0.1:")) {
                        alpha = 0f
                        animate().alpha(1f).setDuration(260L).start()
                    }
                }
            }
            setDownloadListener { url, _, contentDisposition, mimeType, _ ->
                saveToDownloads(url, contentDisposition, mimeType)
            }
            loadDataWithBaseURL(
                null,
                """
                <html><body style='margin:0;background:$splashBg;color:$splashFg;font-family:sans-serif;display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh;gap:12px'>
                  <div style='width:62px;height:62px;border-radius:19px;background:#fbd887;border:2px solid #1a1714;display:grid;place-items:center;color:#1a1714;font-size:30px;font-weight:900'>D</div>
                  <div style='font-size:21px;font-weight:900;letter-spacing:-0.03em'>Dionix</div>
                  <div style='font-size:13px;color:$splashMuted'>Starting media engine...</div>
                </body></html>
                """.trimIndent(),
                "text/html",
                "utf-8",
                null,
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
            appOutputDir = outputDir

            // Unpack bundled ffmpeg/ffprobe shared libs and verify runtime linking.
            var ffmpegInitErr = ""
            try {
                FFmpeg.getInstance().init(applicationContext)
            } catch (exc: Throwable) {
                ffmpegInitErr = "init failed: ${exc.javaClass.simpleName}: ${exc.message.orEmpty()}"
            }

            val configDir = File(filesDir, "config").apply { mkdirs() }
            val py = Python.getInstance()
            val environ = py.getModule("os").get("environ")
            environ?.callAttr("__setitem__", "DIONIX_ANDROID", "1")
            environ?.callAttr("__setitem__", "DIONIX_OUTPUT_DIR", outputDir.absolutePath)
            environ?.callAttr("__setitem__", "DIONIX_CONFIG_DIR", configDir.absolutePath)

            val ffmpegLib = File(applicationInfo.nativeLibraryDir, "libffmpeg.so")
            val defaultUsrLib = File(noBackupFilesDir, "youtubedl-android/packages/ffmpeg/usr/lib")
            val discoveredUsrLib = if (defaultUsrLib.exists()) {
                defaultUsrLib
            } else {
                File(noBackupFilesDir, "youtubedl-android").takeIf { it.exists() }
                    ?.walkTopDown()
                    ?.firstOrNull { it.name.startsWith("libavcodec.so") }
                    ?.parentFile
            }
            if (ffmpegLib.exists()) {
                val ldParts = mutableListOf<String>()
                if (discoveredUsrLib != null && discoveredUsrLib.exists()) {
                    ldParts.add(discoveredUsrLib.absolutePath)
                }
                ldParts.add(applicationInfo.nativeLibraryDir)
                val prevLd = System.getenv("LD_LIBRARY_PATH").orEmpty()
                if (prevLd.isNotEmpty()) ldParts.add(prevLd)
                val ldPath = ldParts.joinToString(":")
                environ?.callAttr("__setitem__", "LD_LIBRARY_PATH", ldPath)

                val probeErr = try {
                    val pb = ProcessBuilder(ffmpegLib.absolutePath, "-version")
                        .redirectErrorStream(true)
                    pb.environment()["LD_LIBRARY_PATH"] = ldPath
                    val proc = pb.start()
                    val out = proc.inputStream.bufferedReader().readText().trim()
                    val code = proc.waitFor()
                    if (code == 0) "" else "exit $code: ${out.lines().firstOrNull().orEmpty()}"
                } catch (exc: Throwable) {
                    "exec failed: ${exc.javaClass.simpleName}: ${exc.message.orEmpty()}"
                }
                if (probeErr.isEmpty()) {
                    environ?.callAttr("__setitem__", "DIONIX_FFMPEG", ffmpegLib.absolutePath)
                } else {
                    ffmpegInitErr = listOf(ffmpegInitErr, probeErr).filter { it.isNotEmpty() }.joinToString(" | ")
                }
            } else {
                ffmpegInitErr = listOf(ffmpegInitErr, "libffmpeg.so missing").filter { it.isNotEmpty() }.joinToString(" | ")
            }
            if (ffmpegInitErr.isNotEmpty()) {
                environ?.callAttr("__setitem__", "DIONIX_FFMPEG_ERROR", ffmpegInitErr)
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

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Downloads & Updates",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "Live download progress and app update status"
            }
            val nm = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
            nm.createNotificationChannel(channel)
        }
    }

    private fun openAppIntent(): PendingIntent {
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        return PendingIntent.getActivity(this, 0, intent, flags)
    }

    private fun startProgressPolling() {
        if (!polling.compareAndSet(false, true)) return
        notifExecutor.execute {
            val nm = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
            try {
                var idleRounds = 0
                var sawActive = false
                while (idleRounds < 2 && !isFinishing) {
                    val port = serverPort ?: break
                    val conn = (URL("http://127.0.0.1:$port/api/jobs").openConnection() as HttpURLConnection).apply {
                        connectTimeout = 2000
                        readTimeout = 3000
                    }
                    val body = try {
                        conn.inputStream.bufferedReader().readText()
                    } catch (_: Throwable) {
                        ""
                    } finally {
                        conn.disconnect()
                    }
                    if (body.isNotEmpty()) {
                        val jobs = JSONObject(body).optJSONArray("jobs")
                        var active: JSONObject? = null
                        if (jobs != null) {
                            for (i in 0 until jobs.length()) {
                                val j = jobs.getJSONObject(i)
                                val st = j.optString("status")
                                if (st == "running" || st == "queued") {
                                    active = j
                                    break
                                }
                            }
                        }
                        if (active != null) {
                            sawActive = true
                            idleRounds = 0
                            val total = active.optInt("total", 0)
                            val done = active.optInt("done", 0)
                            val curPct = active.optDouble("current_percent", Double.NaN)
                            val progress = when {
                                total > 0 -> ((done * 100.0) / total).toInt().coerceIn(0, 100)
                                !curPct.isNaN() -> curPct.toInt().coerceIn(0, 100)
                                else -> 0
                            }
                            val indeterminate = total == 0 && curPct.isNaN()
                            val label = active.optString("current_title").ifBlank { active.optString("label") }
                            val sub = if (total > 0) "$done / $total · $label" else label
                            val notif = NotificationCompat.Builder(this, CHANNEL_ID)
                                .setSmallIcon(android.R.drawable.stat_sys_download)
                                .setContentTitle("Dionix downloading")
                                .setContentText(sub)
                                .setProgress(100, progress, indeterminate)
                                .setOngoing(true)
                                .setOnlyAlertOnce(true)
                                .setContentIntent(openAppIntent())
                                .build()
                            nm.notify(NOTIF_DOWNLOAD_ID, notif)
                        } else {
                            idleRounds += 1
                            if (sawActive && jobs != null && jobs.length() > 0) {
                                val last = jobs.getJSONObject(0)
                                val st = last.optString("status")
                                val ok = last.optInt("succeeded", 0)
                                val fail = last.optInt("failed", 0)
                                val title = if (st == "error") "Download failed" else "Download complete"
                                val text = if (st == "error") {
                                    last.optString("error").ifBlank { "$fail failed" }
                                } else {
                                    "$ok saved" + if (fail > 0) ", $fail failed" else ""
                                }
                                val doneNotif = NotificationCompat.Builder(this, CHANNEL_ID)
                                    .setSmallIcon(android.R.drawable.stat_sys_download_done)
                                    .setContentTitle(title)
                                    .setContentText(text)
                                    .setAutoCancel(true)
                                    .setContentIntent(openAppIntent())
                                    .build()
                                nm.notify(NOTIF_DOWNLOAD_ID, doneNotif)
                                sawActive = false
                            }
                        }
                    }
                    Thread.sleep(1500L)
                }
            } catch (_: Throwable) {
            } finally {
                polling.set(false)
            }
        }
    }

    private fun downloadApkUpdate(url: String, filename: String) {
        updateExecutor.execute {
            val nm = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
            val updateDir = File(cacheDir, "updates").apply { mkdirs() }
            val dest = File(updateDir, filename)
            try {
                val conn = (URL(url).openConnection() as HttpURLConnection).apply {
                    instanceFollowRedirects = true
                    connectTimeout = 15000
                    readTimeout = 60000
                    setRequestProperty("User-Agent", "dionix-android")
                }
                val total = conn.contentLengthLong
                conn.inputStream.use { input ->
                    dest.outputStream().use { output ->
                        val buf = ByteArray(32768)
                        var read = 0L
                        var lastPct = -1
                        while (true) {
                            val n = input.read(buf)
                            if (n <= 0) break
                            output.write(buf, 0, n)
                            read += n
                            val pct = if (total > 0) ((read * 100L) / total).toInt().coerceIn(0, 100) else 0
                            if (pct != lastPct) {
                                lastPct = pct
                                val notif = NotificationCompat.Builder(this, CHANNEL_ID)
                                    .setSmallIcon(android.R.drawable.stat_sys_download)
                                    .setContentTitle("Downloading Dionix update")
                                    .setContentText(if (total > 0) "$filename ($pct%)" else filename)
                                    .setProgress(100, pct, total <= 0)
                                    .setOngoing(true)
                                    .setOnlyAlertOnce(true)
                                    .build()
                                nm.notify(NOTIF_UPDATE_ID, notif)
                            }
                        }
                    }
                }
                conn.disconnect()
                nm.cancel(NOTIF_UPDATE_ID)
                val apkUri = FileProvider.getUriForFile(this, "$packageName.fileprovider", dest)
                val installIntent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(apkUri, "application/vnd.android.package-archive")
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                runOnUiThread { startActivity(installIntent) }
            } catch (exc: Throwable) {
                nm.notify(
                    NOTIF_UPDATE_ID,
                    NotificationCompat.Builder(this, CHANNEL_ID)
                        .setSmallIcon(android.R.drawable.stat_notify_error)
                        .setContentTitle("Update download failed")
                        .setContentText(exc.message ?: "Network error")
                        .setAutoCancel(true)
                        .build(),
                )
            }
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
        val barColor = Color.parseColor(if (dark) "#11100e" else "#faf3ea")
        window.statusBarColor = barColor
        window.navigationBarColor = barColor
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = !dark
            isAppearanceLightNavigationBars = !dark
        }
    }

    private fun saveToDownloads(url: String, contentDisposition: String?, mimeType: String?) {
        val filename = URLUtil.guessFileName(url, contentDisposition, mimeType)
        val root = appOutputDir
        val marker = "/api/files/"
        val localIdx = url.indexOf(marker)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && root != null && localIdx >= 0 && url.startsWith("http://127.0.0.1:")) {
            executor.execute {
                try {
                    val relEncoded = url.substring(localIdx + marker.length).substringBefore("?")
                    val rel = URLDecoder.decode(relEncoded, "UTF-8")
                    val source = File(root, rel).canonicalFile
                    if (!source.path.startsWith(root.canonicalPath) || !source.isFile) {
                        throw IllegalStateException("File not found")
                    }
                    val values = ContentValues().apply {
                        put(MediaStore.Downloads.DISPLAY_NAME, filename)
                        put(MediaStore.Downloads.MIME_TYPE, mimeType ?: "application/octet-stream")
                        put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/Dionix")
                        put(MediaStore.Downloads.IS_PENDING, 1)
                    }
                    val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                        ?: throw IllegalStateException("MediaStore insert failed")
                    contentResolver.openOutputStream(uri)?.use { out ->
                        source.inputStream().use { inp -> inp.copyTo(out) }
                    }
                    values.clear()
                    values.put(MediaStore.Downloads.IS_PENDING, 0)
                    contentResolver.update(uri, values, null, null)
                    runOnUiThread {
                        Toast.makeText(this, "Saved $filename to Downloads/Dionix", Toast.LENGTH_SHORT).show()
                    }
                } catch (exc: Throwable) {
                    runOnUiThread {
                        Toast.makeText(this, "Save failed: ${exc.message}", Toast.LENGTH_SHORT).show()
                    }
                }
            }
            return
        }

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
        notifExecutor.shutdownNow()
        updateExecutor.shutdownNow()
        super.onDestroy()
    }
}
