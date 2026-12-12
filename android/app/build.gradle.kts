import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// URL del servidor por defecto: `echo.serverUrl` en local.properties (no se sube a git).
// En el equipo también se puede cambiar por adb: am start ... -e url ws://IP:8765
val localProps = Properties().apply {
    rootProject.file("local.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) }
}
val serverUrl: String = localProps.getProperty("echo.serverUrl", "ws://192.168.1.10:8765")

android {
    namespace = "com.juan.echo"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.juan.echo"
        minSdk = 30
        // El Echo corre Android 11 (API 30): evitamos reglas de FGS de API 34+.
        targetSdk = 30
        versionCode = 1
        versionName = "0.1"
        buildConfigField("String", "SERVER_URL", "\"$serverUrl\"")
    }
    buildFeatures {
        buildConfig = true
    }

    buildTypes {
        release {
            isMinifyEnabled = false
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

dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
}
