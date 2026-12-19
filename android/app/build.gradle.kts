plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "app.dionix"
    compileSdk = 34

    defaultConfig {
        applicationId = "app.dionix"
        minSdk = 24
        targetSdk = 34
        versionCode = 3
        versionName = "0.2.1"

        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    packaging {
        jniLibs {
            // Keep libffmpeg.so / libffprobe.so extracted under nativeLibraryDir so Android can exec() them.
            useLegacyPackaging = true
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
