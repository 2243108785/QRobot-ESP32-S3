# QRobot v189 固件

固件面向 Seeed Studio XIAO ESP32S3 Sense，使用 OV5640 摄像头和原生 USB。振动驱动的 IN1 接 D1 / GPIO2，IN2 接驱动板 GND，D6 留给启动串口，D7 留空。摄像头使用软件待机。本工程使用 8 MB Flash、PSRAM 和 SPIFFS。

## 生成与编译

在仓库根目录运行以下命令。建议使用 Python 3.11。PlatformIO 平台、Arduino 框架和关键依赖版本在 [platformio.ini](platformio.ini) 中固定。

```powershell
python -m pip install "platformio==6.2.0"
if (-not (Test-Path firmware/include/qrobot_wifi_config.h)) {
    Copy-Item firmware/include/qrobot_wifi_config.example.h firmware/include/qrobot_wifi_config.h
}
notepad firmware/include/qrobot_wifi_config.h
```

将示例密码换成你自己的 8–63 字节热点密码。SSID 示例为 `QRobot`，可改为 1–32 字节的名称。编译会拒绝未更换的占位密码。本地配置文件已加入忽略规则。

```powershell
python -X utf8 firmware/tools/port_606_opt.py --write
python -m platformio run --project-dir firmware
```

固件生成器读取 `templates/`，按顺序应用 `tools/` 里的补丁，生成 `src/main.cpp` 和 `data/index.html`。省略 `--write` 可检查补丁是否还能匹配。历史补丁定义已冻结在 `templates/patch_catalog.json`，这里保留 v189 的软件摄像头分支。修改固件或设备根页面时，改模板或补丁后重新生成。

## SPIFFS 与烧写

生成 Android 页面后，SPIFFS 将包含设备根页面、APP 页面和公共版 QRobot 标志。以下示例假设设备在 COM3，先用 `python -m platformio device list` 核对本机串口。

```powershell
python -X utf8 android/tools/build_app_page3.py --write
python -m platformio run --project-dir firmware --target buildfs
python -m platformio run --project-dir firmware --target upload --upload-port COM3
python -m platformio run --project-dir firmware --target uploadfs --upload-port COM3
```

输出位于 `firmware/.pio/build/seeed_xiao_esp32s3/`。`upload` 写入程序，`uploadfs` 写入设备内部网页分区。启动后，用手机或电脑加入自己配置的热点，再访问 [设备首页](http://192.168.4.1/)。

本地目录 `lib/ESP32-OV5640-AF/` 收录 Eric Nam 的 OV5640 自动对焦库 0.1.1 源码与 [MIT 许可](lib/ESP32-OV5640-AF/LICENSE)。摄像头基础驱动由固定版本的 Arduino-ESP32 框架提供。
