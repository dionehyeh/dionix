import com.android.build.api.variant.FilterConfiguration

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val baseVersionCode = 4
val baseVersionName = "0.3.0"

android {
    namespace = "app.dionix"
    compileSdk = 34

    defaultConfig {
        applicationId = "app.dionix"
        minSdk = 24
        targetSdk = 34
        versionCode = baseVersionCode
        versionName = baseVersionName
    }

    // Consistent release signing via CI/env secrets so APK updates never hit "package conflicts / already exists".
    signingConfigs {
        create("release") {
            val ksPath = System.getenv("ANDROID_KEYSTORE_PATH")
            if (!ksPath.isNullOrBlank() && file(ksPath).exists()) {
                storeFile = file(ksPath)
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS")
                keyPassword = System.getenv("ANDROID_KEY_PASSWORD")
            }
        }
    }

    // Split APKs by ABI so users download ~1 ffmpeg bundle instead of both (cuts ~95 MB nearly in half).
    splits {
        abi {
            isEnable = true
            reset()
            include("arm64-v8a", "armeabi-v7a")
            isUniversalApk = false
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            val releaseConfig = signingConfigs.getByName("release")
            if (releaseConfig.storeFile != null) {
                signingConfig = releaseConfig
            }
        }
    }

    packaging {
        jniLibs {
            // Keep libffmpeg.so / libffprobe.so extracted under nativeLibraryDir so Android can exec() them.
            useLegacyPackaging = true
        }
        resources {
            excludes += listOf(
                "META-INF/DEPENDENCIES",
                "META-INF/LICENSE*",
                "META-INF/NOTICE*",
                "META-INF/*.kotlin_module",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

androidComponents {
    onVariants { variant ->
        variant.outputs.forEach { output ->
            val abi = output.filters.find { it.filterType == FilterConfiguration.FilterType.ABI }?.identifier
            val abiOffset = when (abi) {
                "armeabi-v7a" -> 1
                "arm64-v8a" -> 2
                else -> 0
            }
            output.versionCode.set(baseVersionCode * 10 + abiOffset)
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        extractPackages("certifi")
        pip {
            install("yt-dlp>=2024.11.0")
            install("yt-dlp-ejs>=0.1.0")
            install("gallery-dl>=1.27.0")
            install("certifi>=2024.0.0")
        }
    }
    sourceSets {
        getByName("main") {
            // Reuse the single Python core directly — zero duplicated business logic.
            srcDir("../../src")
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1")
}
