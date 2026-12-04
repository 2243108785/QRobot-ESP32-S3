# QRobot G20 Android APP

Android 工程对应 QRobot v189，应用包名为 `com.qrobot.g20`，版本为 1.89（89）。APP 使用内置 WebView 页面，设备控制和画面都通过机器人本地热点接入。电脑主页由设备另外提供。

## 构建准备

- Clone 整个仓库。APP 页面和固件网页共享 `firmware/data/logo.png` 中的 QRobot 字标。
- Android SDK Platform 35、Platform Tools 和 JDK 17 或 21。可以让 Android Studio 配置本地 SDK，或在构建前设置 `ANDROID_HOME`。工程最低 Android API 为 26。
- Python 3，供 Gradle 生成网页。默认 Windows 寻找 `python`，macOS 和 Linux 寻找 `python3`。可将环境变量 `QROBOT_PYTHON` 指向 Python 可执行文件。
- 首次构建需要联网获取 Gradle 8.13 和 Android 依赖。依赖已缓存时可加 `--offline`。Gradle Wrapper 已随仓库提供，下载由官方发布的 SHA-256 校验。[Gradle 官方校验值](https://gradle.org/release-checksums/)

## 获取云卓 RCSDK

从云卓的官方 RCSDK 示例或支持渠道取得 **`rcsdk-v1.9.2.aar`**，存放在仓库内相对位置 **`android/app/libs/rcsdk-v1.9.2.aar`**。构建会检查该文件。仓库仅提供本项目的集成代码，云卓 SDK 和包含该 SDK 的 APK 由获得授权的开发者在本机使用相应厂商版本构建。[云卓 RCSDK 官方示例](https://gitee.com/skydroid/rcsdk-demo/blob/master/README.md) · [云卓官方下载中心](https://skydroidglobal.com/pages/download-center)

本项目验证使用的 AAR 包含 `arm64-v8a` 和 `armeabi-v7a`，SHA-256 为 `E5977BA3292246BCEE026DEFDB8563A18ADC9D5573FDFB20A6880EE469F0FDE2`。可以用以下命令核对文件来源。

```powershell
# 在仓库根目录
Get-FileHash -LiteralPath '.\android\app\libs\rcsdk-v1.9.2.aar' -Algorithm SHA256
```

## 生成网页和 APK

在仓库根目录运行一次以下命令，会同时生成 Android 资产和 SPIFFS 的 `app.html`。

```powershell
python .\android\tools\build_app_page3.py --write
```

两份网页分别在 `android/app/src/main/assets/index_app.html` 和 `firmware/data/app.html`。开发时修改 `android/tools/build_app_page3.py` 或它的布局输入 `android/tools/index_app_base.html` 并重新生成。APP 使用自己的内置资产。更新板上的 SPIFFS 要另行打包和烧写。

构建过程也会自动生成 APK 内的网页。只需要 APK 时，可直接进入 `android` 构建。

```powershell
Set-Location .\android
.\gradlew.bat assembleDebug
```

```bash
cd android
bash ./gradlew assembleDebug
```

APK 输出在 `android/app/build/outputs/apk/debug/app-debug.apk`。可以复制为 `QRobot_v189.apk` 后通过 G20 文件管理器安装。USB 调试设备已授权时，也可在 `android` 目录执行以下命令。

```powershell
adb devices -l
adb install -r .\app\build\outputs\apk\debug\app-debug.apk
adb shell am start -n com.qrobot.g20/.MainActivity
```

覆盖安装需要与 G20 已安装版本使用相同签名证书。不同电脑的调试签名可能不同。出现 `INSTALL_FAILED_UPDATE_INCOMPATIBLE` 时，用与原安装包相同的签名材料构建，或先保留设置等数据再卸载旧版。签名密钥保存在本机。仅有 x86/x86_64 ABI 的 Android 模拟器无法直接加载该 ARM SDK。

## 联机和遥控排查

在 G20 的 Wi-Fi 设置连接固件配置的热点，然后用浏览器打开 `http://192.168.4.1/version` 确认设备在线。APP 预设机器人地址为 `192.168.4.1`。设备的 80 口提供控制和状态，81 口推流，82 口下载媒体，83 口提供 WebSocket。

G20 实体按键和轴由云卓 SDK 读取。APP 前台可用以下命令查看连接和通道日志。

```powershell
adb logcat -s 'RcStick:D' 'QRobot:D' '*:S'
```

另有只记录 Android 系统输入事件的诊断页，可用 `adb shell am start -n com.qrobot.g20/.RemoteMapActivity` 打开。通道映射在 [RcStick.kt](app/src/main/java/com/qrobot/g20/RcStick.kt)，页面桥在 [PageDrive.kt](app/src/main/java/com/qrobot/g20/PageDrive.kt)。

普通浏览器可验证网页和视频。G20 的实体通道、实机显示帧率和操控手感需要用真实设备验收。
