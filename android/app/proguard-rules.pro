# Keep Chaquopy Python runtime & AndroidBridge JavascriptInterface
-keep class com.chaquo.python.** { *; }
-keepclassmembers class app.dionix.MainActivity$AndroidBridge {
    @android.webkit.JavascriptInterface <methods>;
}

# Keep youtubedl-android FFmpeg wrapper
-keep class com.yausername.ffmpeg.** { *; }
-keep class com.yausername.youtubedl_android.** { *; }
-dontwarn org.apache.commons.compress.**
