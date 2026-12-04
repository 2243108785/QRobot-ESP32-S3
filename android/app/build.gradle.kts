plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val vendorRcSdk = layout.projectDirectory.file("libs/rcsdk-v1.9.2.aar").asFile

android {
    namespace = "com.qrobot.g20"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.qrobot.g20"
        minSdk = 26
        targetSdk = 35
        versionCode = 89
        versionName = "1.89"
    }

    signingConfigs {
        getByName("debug") {
            enableV1Signing = true
            enableV2Signing = true
            enableV3Signing = true
        }
    }

    buildFeatures {
        viewBinding = true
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
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation(files(vendorRcSdk))
}

val generateAppPage by tasks.registering(Exec::class) {
    val tools = rootProject.layout.projectDirectory.dir("tools")
    val script = tools.file("build_app_page3.py")
    val platformPython = if (System.getProperty("os.name").startsWith("Windows", ignoreCase = true)) "python" else "python3"
    val python = providers.environmentVariable("QROBOT_PYTHON").orElse(platformPython)

    inputs.files(script, tools.file("index_app_base.html"), rootProject.file("../firmware/data/logo.png"))
    outputs.file(layout.projectDirectory.file("src/main/assets/index_app.html"))
    commandLine(python.get(), script.asFile.absolutePath, "--write", "--app-only")
}

val verifyVendorRcSdk by tasks.registering {
    doLast {
        check(vendorRcSdk.isFile) {
            "Missing app/libs/rcsdk-v1.9.2.aar. Obtain it from Skydroid and follow android/README.md."
        }
    }
}

tasks.named("preBuild") {
    dependsOn(generateAppPage, verifyVendorRcSdk)
}

