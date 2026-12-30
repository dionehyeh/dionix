plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val baseVersionCode = 5
val baseVersionName = "0.4.0"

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

    // ABI product flavors (compatible with Chaquopy's ndk.abiFilters requirement).
    // Each APK ships only one ffmpeg zip bundle, cutting ~95 MB roughly in half.
    flavorDimensions += "abi"
    productFlavors {
        create("arm64") {
            dimension = "abi"
            versionCode = baseVersionCode * 10 + 2
            ndk {
                abiFilters += listOf("arm64-v8a")
            }
        }
        create("armv7") {
            dimension = "abi"
            versionCode = baseVersionCode * 10 + 1
            ndk {
                abiFilters += listOf("armeabi-v7a")
            }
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

// Mirror flavor APKs into outputs/apk/<buildType>/ with clean release filenames so CI globs pick them up.
val abiMap = mapOf("Arm64" to "arm64-v8a", "Armv7" to "armeabi-v7a")
tasks.configureEach {
    for ((flavorCap, abiName) in abiMap) {
        val flavorLower = flavorCap.lowercase()
        for (btCap in listOf("Debug", "Release")) {
            val btLower = btCap.lowercase()
            if (name == "assemble$flavorCap$btCap") {
                doLast {
                    val srcDir = layout.buildDirectory.dir("outputs/apk/$flavorLower/$btLower").get().asFile
                    val dstDir = layout.buildDirectory.dir("outputs/apk/$btLower").get().asFile
                    dstDir.mkdirs()
                    srcDir.listFiles()?.firstOrNull { it.extension == "apk" }?.let { apk ->
                        apk.copyTo(File(dstDir, "dionix-android-$abiName.apk"), overwrite = true)
                    }
                }
            }
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1")
}
