# ESP32-S3 USB/IP · CMSIS-DAP v2 + CDC-ACM

**用一块 ESP32-S3 给 STM32 无线烧录、收发串口数据。** 电脑连上探针的 Wi-Fi 后，用 USB/IP 把它导入 Windows，就能看到一个 CMSIS-DAP v2 调试器和一个标准 COM 串口（CDC-ACM）。电脑需要 USB/IP 驱动，无需专用无线接收器。

**实验版** · 默认导入一个 USB 复合设备，调试器和串口一起使用。也可以在构建时选择**双设备模式**，按需单独导入或分离调试器和串口。两种模式都支持[在线调整串口波特率](#在线调整串口波特率)和 [DAP 组合命令](#dap-组合命令)。

**连续向目标板写入大块串口数据时，建议用双设备模式调试。** 本版两种模式均通过 Windows 和 Ubuntu 虚拟机的串口收发与 SWD 读取检查，也在 Windows 上完成了常规 Keil 下载和调试。连续大块写入期间，默认模式的 Keil 断点检查失败，退出调试后 STM32 可能仍停机。双设备通过了这项[并发测试](#本版实测)，但 STM32 停机期间仍可能丢失串口数据。

[首次安装](#首次安装) · [已有探针](#接线) · [Windows 连接](#连接探针) · [Linux 连接](#linux-连接) · [验证收发与下载](#首次验证) · [常见问题](#常见问题) · [实测范围](VALIDATION.md) · [版本发布](https://github.com/PanicBeforeUse/esp32s3-usbip-dap-cdc/releases) · [English](README.md)

## 什么时候用

**当你受限于 *有线的有限* ，想要摆脱下列情况：**

- **担心电流倒灌USB口导致电脑烧毁——USB隔离器用户。**

- **被迫频繁插拔调试器，希望调试器只需要插拔一次。**

- **想看串口发出的数据，但是不想要线缆。**

---

**那现在就可以考虑 *无线的无限* 了！**
先断开一切目标板与电脑的线缆，接着连接调试器创建的热点WiFi，通过 USB/IP
导入设备，然后享受以下权利：

- **~~无需担心电流倒灌~~，目前没有电流倒灌WiFi的报告。**

- **项目开始时插一次，项目完成后拔一次。**

- **无线串口透传功能。**

- **接近本地 USB 设备的使用体验，在串口调试助手中直接选择并打开对应的 COM 口即可收发串口数据。**

- **大幅削减处理接线错误的预算——对比几千元的电脑（涨价中），烧毁一个几十元的ESP32S3明显省了不少预算。**

---

**小车能跑多远，别让 USB 线说了算。**

备战电赛，小车一进弯就跑偏。你想看看左右轮的速度曲线，可车还没跑到弯道，USB 线就到头了。

改两行代码，又得把车抱回来，插上调试器、烧录、拔线，再把车放回起点？给电机上电前，还要检查一遍 USB 隔离器，担心接错线，电流沿着 USB 线倒灌，把电脑主板也搭进去？

**试试这款 ESP32-S3 无线调试器。让探针跟着小车走，电脑留在桌上。**

用一块带 16 MiB Flash 的 ESP32-S3 开发板和几根杜邦线就能搭起来，面包板可选。把探针固定在主控旁边，接好调试线和串口线，由车侧供电。电脑通过 Wi-Fi 连接探针。

- **一块探针，两种功能。** 默认在 Windows 上导入一次，就能得到 CMSIS-DAP v2 调试器和标准 COM 串口，省下一块无线串口模块。
- **行驶时看曲线，停稳后刷程序。** 让主控通过串口发送左右轮速，试试在 [VOFA+](https://vofa.plus/) 里打开新增的 COM 口，按主控的数据格式绘图。小车停稳、禁用电机驱动后，就能无线烧录下一版程序。
- **把重复操作交给 Codex。** 推荐搭配 VS Code、Arm Keil Studio 和 [CMSIS Developer Assistant](https://marketplace.visualstudio.com/items?itemName=Arm.cmsis-developer-assistant)。让 Codex 帮你改代码，通过模型上下文协议（MCP）调用构建工具，等你确认写入目标和范围后再烧录、核对串口应答。

```text
+------------ PC ------------+
|      Codex (optional)      |
|             | MCP          |
|  VS Code + Arm Keil Studio |
|             |              |
|      USB/IP client         |
+-------------+--------------+
              | Wi-Fi
+-------------+--------------+
|          ESP32-S3          |
|         /        \         |
|       SWD        UART      |
|         \        /         |
|           STM32            |
| Mobile device, local power |
+----------------------------+
```

> **少一根 USB 线，少一条导电路径。** 车侧独立供电，且没有其他电源、线缆或仪器把两侧连通时，电脑与小车之间没有直接电气连接。探针和主控仍然共地，接线错误可能同时损坏两者。本项目没有隔离耐压或设备保护评级，不能替代有明确防护要求的 USB 隔离器。

[已有实测](VALIDATION.md)来自静止台架。本版探针与 VOFA+ 的兼容性、移动时的通信距离和抗干扰能力仍待验证。正式参赛前请核对当届规则对无线通信、联网和 AI 工具的要求。

## 单设备还是双设备

| 使用场景 | 建议 |
|---|---|
| 日常烧录、调试、看日志，或发一条命令等一次回复 | 用默认单设备，一次导入即可。 |
| 电脑连续向目标板发送大块数据，上一笔还没写完就提交下一笔，同时需要断点或单步 | 选双设备，串口和调试各走一条 TCP 连接。 |
| 需要单独导入、分离调试器或串口 | 选双设备。两路仍共用同一个 Wi-Fi 热点。 |

**选型时看有多少写入在排队，以及调试能否等到写完。** 同样大小的文件，逐块等回复和一次排入多块，对调试的影响可能不同。以 115200 波特、8N1 为例，串口每秒最多传输约 11.25 KiB，发完 64 KiB 约需 5.69 秒。双设备可以让调试请求单独传输，串口本身的速率不变。

[Windows 实测](VALIDATION.md#serial-burst-size-and-debug-latency)中，115200 波特下连续提交 68 KiB 和 70 KiB，单设备的 `DAP_Info` 往返时间中位数从 **6.64 ms** 增至 **153.08 ms**。提交 80 KiB 时，**单设备约 1.05 秒，双设备约 7.64 ms**。主机和提交方式会影响结果，[Keil 断点另测](VALIDATION.md#concurrent-serial-writes-and-keil-debugging)。切换模式需[重新构建并刷写探针](#2-填写本地配置)。

## 选工具

| 你想做什么 | 推荐组合 |
|---|---|
| 首次制作探针 | Git + [ESP-IDF 6.1](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/get-started/index.html)，通过 USB 线给 ESP32-S3 安装固件 |
| 日常开发 STM32 | Windows 11 + [usbip-win2](https://github.com/vadimgrn/usbip-win2/releases/tag/v.0.9.8.1) + VS Code + [Arm Keil Studio Pack](https://marketplace.visualstudio.com/items?itemName=Arm.keil-studio-pack)。也可用 Keil µVision 搭配串口助手 |
| 让 AI 协助操作（可选） | 在 VS Code 加装 [CMSIS Developer Assistant](https://marketplace.visualstudio.com/items?itemName=Arm.cmsis-developer-assistant)，让 Codex 通过模型上下文协议（MCP）调用构建、下载和串口工具，减少切换窗口和手动抄录结果 |

MCP 运行在电脑上。已有探针、只用串口时，电脑端仅需 USB/IP 客户端、驱动和串口助手。使用云端 AI 时，给电脑另留一条上网路径。建议在连接探针热点前下载好依赖、驱动和器件包。

> **给 AI 助手的首次检查提示词**
>
> 先只读核对本仓库的配置和验证范围。列出两块板各自的固件、已识别的端口、缺少的依赖和可行的恢复办法。不要输出口令。缺少 USB 编号时不要代填。写入前告诉我目标、镜像、擦除范围与备份校验结果，未经授权不要擦除或写入。

## 首次安装

**先检查 USB 编号。** 构建需要有权使用的厂商编号（VID）及该厂商分配的产品编号（PID）。默认模式需要一个 PID，双设备模式需要两个不同的非零 PID。通过 Wi-Fi 导入后，Windows 仍会用它们识别设备。源码许可不授予上游编号的使用权，模板特意留空。没有可用编号时可以先克隆并做[离线检查](VALIDATION.md#offline-check)，无需连接板子。参见 [USB-IF 编号政策](https://usb.org/usb-if-policy-regarding-vendor-id-numbers-vids)和 [Keil 默认编号说明](https://www.keil.com/pack/Doc/MW/USB/html/group__usbd.html)。

### 1. 从 GitHub 获取源码

在已启用 ESP-IDF 6.1 的 PowerShell 中进入存放项目的父目录。复制本页 **Code → HTTPS** 的仓库地址。请用 Git 克隆以取得固定的 `corsacOTA` 子模块，直接下载 ZIP 会缺少子模块内容。

```powershell
$repo = Read-Host '粘贴本项目的 HTTPS 克隆地址'
git clone --recurse-submodules -- $repo esp32s3-usbip-dap-cdc
if ($LASTEXITCODE -ne 0) { throw '克隆未完成，请检查仓库地址和子模块' }
Set-Location esp32s3-usbip-dap-cdc
git submodule status -- components/corsacOTA
```

子模块版本应以 `3d54797` 开头，前面没有 `-` 或 `+`。已克隆但缺子模块时，在仓库根目录运行 `git submodule update --init -- components/corsacOTA`。

### 2. 填写本地配置

```powershell
if (-not (Test-Path usb_ids.local.cmake)) {
    Copy-Item usb_ids.example.cmake usb_ids.local.cmake
}
if (-not (Test-Path main/wifi_local.h)) {
    Copy-Item main/wifi_local.example.h main/wifi_local.h
}
if (-not (Test-Path sdkconfig)) {
    Copy-Item sdkconfig.bench sdkconfig
}
```

| 文件 | 配置项 | 作用及填写方式 |
|---|---|---|
| `usb_ids.local.cmake` | `PROBE_USB_VID` | USB 厂商编号。必填，非零，格式为 `0x` 加四位十六进制数 |
| `usb_ids.local.cmake` | `PROBE_USB_PID` | 仅默认模式填写，复合设备的 PID，格式同上，保留前导零 |
| `usb_ids.local.cmake` | `PROBE_USB_DAP_PID`、`PROBE_USB_CDC_PID` | 仅双设备模式填写，依次为调试器和串口的 PID，格式同上 |
| `main/wifi_local.h` | `PROBE_AP_SSID` | 电脑要连接的热点名。默认 `ESP32S3-DAP`，可改为 1–32 字节 |
| `main/wifi_local.h` | `PROBE_AP_PASSWORD` | 热点口令。去掉行首 `//`，将示例值替换为独立的 8–63 个 ASCII 字符 |

**切换模式前**，等目标板回复最后一条重要命令，退出调试并关闭串口工具。按 [Windows](#首次验证) 或 [Linux](#linux-连接) 的分离步骤，逐个释放这台探针的旧映射，确认列表中已没有它。保留其他设备的映射。

**从 v0.2.0 升级。** 上面的命令会保留已有的 `sdkconfig`，旧配置里的 TCP 参数也会保留。请先备份旧文件，再从本版 `sdkconfig.bench` 重新复制一份 `sdkconfig`，按需恢复个人设置。两种模式均应保留 `CONFIG_LWIP_TCP_WND_DEFAULT=23040` 和 `CONFIG_LWIP_TCP_RECVMBOX_SIZE=32`。

**选择一种模式。** 只编辑本地副本，保留仓库配置和模板原样。

- **默认单设备**　保持 `CONFIG_AIDB_DUAL_USB` 关闭，填写 VID 和 `PROBE_USB_PID`，另两个 PID 留空。
- **双设备**　在 `sdkconfig` 中设置 `CONFIG_AIDB_DUAL_USB=y`（已有该项就替换，否则另起一行添加）。填写 VID 和两个独立 PID，`PROBE_USB_PID` 留空。若沿用旧的编号文件，可对照[编号模板](usb_ids.example.cmake)补齐字段。

**切回默认模式**时，把 `sdkconfig` 中的 `CONFIG_AIDB_DUAL_USB=y` 改为 `# CONFIG_AIDB_DUAL_USB is not set`。保留 VID，填回 `PROBE_USB_PID`，清空 `PROBE_USB_DAP_PID` 和 `PROBE_USB_CDC_PID`。

每次切换都要按下面第 3、4 步重新构建并通过 USB 线刷写 **ESP32-S3**。重新连接热点后，按新模式导入并核对硬件 ID 和端口。默认模式的 `1-1` 同时提供调试器和串口，双设备模式的 `1-1` 是调试器，`1-2` 是串口。重新确认串口号，别沿用旧映射的端口号。

Git 忽略 `sdkconfig`、`usb_ids.local.cmake` 和 `main/wifi_local.h`。热点配置见[模板](main/wifi_local.example.h)。**编译后的固件仍含热点口令**。构建检查不能验证编号授权。双设备的 USB 序列号会暴露探针的出厂 MAC 地址，分享日志或截图前请脱敏。[设备身份细节](THIRD_PARTY_NOTICES.md#usb-device-identity)

### 3. 构建并检查探针固件

```powershell
idf.py -B build-bench -D SDKCONFIG=sdkconfig -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.bench.defaults' -D IDF_TARGET=esp32s3 build
if ($LASTEXITCODE -ne 0) { throw '构建失败，停止安装' }
python -m esptool --chip esp32s3 image-info build-bench/wireless_esp_dap.bin
Get-Content build-bench/flash_args
```

确认镜像适用于 ESP32-S3、16 MiB Flash，校验有效。核对本次生成的写入清单，首次安装应包括引导程序、分区表和应用。工具链版本见[构建说明](README.md#build-the-esp32-s3-firmware)。

### 4. 通过 USB 线写入 ESP32-S3

**这一步会覆盖探针板上的内容。** 先只接 ESP32-S3，核对容量、分区、每段写入范围和有线下载口。若板上有需保留的内容，先备份并验证可恢复。无法确认时停在上一步。下列命令沿用同一构建目录，使用 [ESP-IDF 的 flash 操作](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/tools/idf-py.html)。

```powershell
$probePort = Read-Host '输入 ESP32-S3 的有线下载口，如 COM 加数字'
if ($probePort -notmatch '^COM[0-9]+$') { throw '请核对有线下载口' }
idf.py -B build-bench -p $probePort flash
```

写入校验成功、开发板启动后，应能搜到你配置的热点。如需核查启动日志，参考配置从 ESP32-S3 原生 USB 控制台输出 `2.4 GHz AP` 和 `UART1 TX17 RX18 115200 8N1`。

## 接线

断电后连接两板。参考台架使用 **3.3 V 逻辑电平**，下表仅列信号与地线，供电按各自板卡设计核对。串口发送接对端接收。GPIO 编号均指探针端，目标端请按原理图和程序实际启用的串口接线。如需断开电脑与车侧的有线连接，先核对车侧供电，再移除电脑 USB 线和其他导电路径。

| ESP32-S3 探针 | 方向 | 目标板信号 |
|---|:---:|---|
| GPIO11（SWDIO） | ↔ | SWDIO |
| GPIO12（SWCLK） | → | SWCLK |
| GPIO17（TX） | → | RX |
| GPIO18（RX） | ← | TX |
| GND | 共地 | GND |

GPIO13 预留给复位，参考台架未接。探针引脚和热点频道目前固定，串口波特率可以在电脑端切换。

**让目标板 RX 空闲时保持高电平。** 探针上电或复位时，GPIO17 可能短暂处于高阻态。目标 RX 悬空时，噪声可能被误判为起始位，产生杂字节或帧错误，影响第一条命令。如果没有可靠的外部上拉或其他高电平偏置，建议先启用目标 RX 引脚的内部上拉，再开启串口接收。内部上拉要等目标程序配置引脚后才生效。若上电初期也需要保持高电平，请按电路选用合适的外部上拉。

## 连接探针

**安装驱动。** 安装 [usbip-win2 客户端和驱动](https://github.com/vadimgrn/usbip-win2/releases/tag/v.0.9.8.1)，按安装提示完成重启。参考版本为 0.9.8.1。给两板供电，连接自己设置的热点。热点使用 2.4 GHz 频道 1，限一台客户端。仅在可信环境使用。

**先查现状。** 在 PowerShell 查看已导入设备。若路径不同，改成实际安装位置。

```powershell
$usbip = 'C:/Program Files/USBip/usbip.exe'
& $usbip port
```

**按固件模式导入。** 先核对固件模式和已有映射。每个设备同时只允许一个导入连接，分别记下新增的 **USB/IP 端口号**，退出时要用。只需要双设备模式的串口时，跳过第一条 `attach`。

默认模式的 `1-1` 同时提供调试器和串口。双设备模式的 `1-1` 只提供调试器（`AIDB CMSIS-DAP`）。

```powershell
& $usbip attach -r 192.168.4.1 -b 1-1 --once --receive-mode zero-copy
& $usbip port
```

双设备模式下，需要串口（`AIDB UART`）时单独导入 `1-2`。

```powershell
& $usbip attach -r 192.168.4.1 -b 1-2 --once --receive-mode zero-copy
& $usbip port
```

**核对结果。** 在 Windows 设备管理器对照本地 VID/PID，确认调试器绑定 WinUSB，串口显示为新增的 COM 口。双设备模式下，两者的 PID 不同、序列号相同。只导入一路时只检查该路。若工具按旧编号筛选，更新筛选条件。

```text
  Keil / pyOCD          Serial terminal
       |                       |
    WinUSB               USB Serial
       +-----------+-----------+
          USB/IP (usbip-win2)
                   |
            Wi-Fi / TCP/IP
                   |
        ESP32-S3 USB/IP server
       +-----------+-----------+
  CMSIS-DAP v2             CDC-ACM
       | SWD                   | UART
       +--------- STM32 -------+
```

**分清三个端口。** 有线 COM 用来安装探针固件。无线 COM 用来收发 STM32 数据。USB/IP 端口号用来管理这一次设备导入。三者分别查看，不能互换。

## Linux 连接

安装 Linux `usbip` 客户端并确认 `vhci_hcd` 已加载。连上探针热点后，先用 `usbip port` 查看已有映射。只导入尚未连接的设备。

- `sudo usbip attach -r 192.168.4.1 -b 1-1` 导入默认复合设备，或双设备模式的调试器。
- `sudo usbip attach -r 192.168.4.1 -b 1-2` 仅用于双设备模式的串口。

核对 VID/PID 和序列号，选用相应的 `/dev/ttyACM*`。退出时关闭占用该设备的工具，用 `usbip port` 查到本地端口号，替换 `sudo usbip detach -p PORT` 中的 `PORT` 后执行。双设备可以分别分离。

## 首次验证

**先验证连接，再决定是否改写目标板。** 只想看串口日志时，可以直接做第 2 项。

1. **只读识别。** 在 Keil µVision 或 VS Code 配套的下载工具（如 pyOCD）中选择 CMSIS-DAP 和 SWD，从 100 kHz 开始。关闭自动下载，核实目标型号、连接和调试端口读数。能读到调试端口只证明通信已建立，仍需核实目标型号与容量。
2. **双向收发。** 打开无线串口（Windows 的 COM 口或 Linux 的 `/dev/ttyACM*`），选择与目标板一致的波特率（探针上电默认 **115200**），使用 **8 位数据、无校验、1 位停止、无流控**。串口工具应置位 **DTR（数据终端就绪）**，固件据此启用转发。等目标程序启动后，发一条它支持的无副作用查询，核对回复，再发下一条。收到启动日志能验证接收方向。要验证发送方向，目标程序还得支持命令应答。
3. **无线烧录（会改写 STM32）。** 本版两种模式都用 Keil µVision 验证过下载和恢复，测试程序只改动了 STM32 Flash 的第一页。先核实目标工程、可恢复的备份、擦除范围和下载算法。用 Keil 的 Download 或已配置的 pyOCD 下载流程写入 **STM32 工程生成的程序**。禁止把探针的 `wireless_esp_dap.bin` 写给 STM32。读回比对后启动目标程序，核对版本、心跳或新串口应答。首次用临时程序试验时，再恢复原程序并复核。实际擦除范围取决于目标工程和工具设置。
4. **正常退出。** 等目标板回复最后一条需要确认的命令，再关闭占用待分离设备的工具。双设备模式可以保留另一路。以下是 Windows 命令，请先核对要分离的 USB/IP 端口号。全部退出时，每个已导入的端口分别执行一次，确认列表中已没有这台探针。

```powershell
& $usbip port
$importPort = Read-Host '输入本次 USB/IP 导入端口的数字'
if ($importPort -notmatch '^[0-9]+$') { throw '请重新核对 USB/IP 端口号' }
& $usbip detach -p $importPort
& $usbip port
```

### 在线调整串口波特率

目标板的串口从 115200 改成了 9600？在电脑的串口助手里也改成 9600 就行，探针不用重刷。探针支持 **9600、19200、38400、57600、115200、230400、460800、921600**，重启后恢复到 115200。v0.2.0 对八档均做了离线测试，实板常规收发使用 115200，另在 9600 和 115200 下通过 USB/IP 验证了大块写入和取消。

改速前，先暂停两端收发，等发送完成并读完旧数据。探针还在发送时会拒绝改速。切换到不同波特率时，探针会清空接收缓存。目标板的串口配置仍由目标程序决定。

收发时保持 DTR 置位。DTR 拉低期间收到的数据可能在恢复转发时被丢弃。

**重要命令请等目标板回复后再关闭串口。** 如果串口工具在关闭时拉低 DTR，探针会停止接受新写入。正常情况下，软件队列里的数据全部交给 UART 硬件后，探针就会确认这次 DTR 请求。此时硬件可能还在发送最后几个字节，电脑显示关闭成功也不能证明目标板已收到完整命令。取消仍在等待的写入时，已经交给 UART 硬件的字节也无法撤回。

### DAP 组合命令

自己写上位机时，可以用 `DAP_ExecuteCommands` 在一包里执行多条命令，也可以用 `DAP_QueueCommands` 先把命令分包排队，再用 `DAP_ExecuteCommands` 触发执行。探针总共能容纳 10 包请求，执行中的命令和未读的应答也会占位。没有其他请求占位时，最多先排 9 包，给触发包留一个位置。中途有命令失败，目标板上已经完成的操作不会回滚。

## 本版实测

两种模式分别构建，在同一套静止台架上测试。下表区分常规调试和串口连续大块写入期间的调试。

| 场景 | 结果与范围 |
|---|---|
| Windows | 两种模式下均验证了 USB/IP 导入、串口收发和 SWD 读取。默认模式首次连接热点失败，重试后通过。本轮未在 Windows 测试断网恢复。 |
| Ubuntu 虚拟机 | 两种模式均通过首次导入、正常重导入和 Wi-Fi 中断后的恢复检查。断网后原串口句柄失效，需重新导入并打开串口。 |
| Keil µVision 常规操作 | 两种模式均完成下载、独立全片读回、启动、原程序恢复，以及断点、读内存、单步和退出检查。 |
| Windows 上连续大块串口写入与 Keil 调试并发 | 每种模式在两档负载下各测一次。默认模式两次断点检查均失败，其中一次退出后 STM32 仍停机，核实状态后通过受控复位恢复。双设备两次都能在写入期间完成断点、读内存和单步。 |

**串口写入成功不能证明目标板收齐了数据。** 双设备测试中，目标程序的接收状态与无效输入行相符，原因未确定。STM32 停机时，程序可能来不及处理收到的字节。重要数据请在停机前暂停发送，确认目标恢复运行后再继续，并核对回复或校验结果。Linux 大流量并发、长时间运行和断网后续接原 Keil 会话仍未验证。

## 历史实测

以下是 **v0.2.0 单复合设备**的记录。静止台架使用带 16 MiB Flash 的 ESP32-S3 和 STM32F103C8T6，电脑通过 USB 给探针供电，目标板独立供电。两板共地，目标 RX 已上拉，未接复位线。电脑和虚拟机轮流导入同一台探针。

| 场景 | 实测结果 |
|---|---|
| Windows 11 | 串口收发期间能读取 SWD 并执行 DAP 组合命令。关闭两个客户端、保留映射再断网，恢复 Wi-Fi 后映射自动恢复。未测试原 Keil 会话能否续接。 |
| Ubuntu 虚拟机 | 首次导入、分离后重新导入均能收发串口并读取 SWD。串口打开时断网，旧句柄失效，重新导入并打开串口后恢复。 |
| 串口大块写入 | 两档实测速率下，目标板收到的数据均与预期一致，调试查询先于大块写入完成。另测了取消仍在等待的写入。当时没有测试多笔大块写入同时等待完成时的 Keil 调试。 |
| 串口停读 | Windows 应用暂停读取时，有一次少了一个 64 字节帧，系统没有报错。另一次直接通过 USB/IP 停读至超过探针接收容量，收到了溢出通知。两个测试的停读位置不同。 |
| Keil µVision | 首次下载报错，读回确认原程序完整。重新导入后下载成功，恢复原程序前后均做了全片比对。另一次单步后意外退出调试，目标仍停机。后续复测下载成功，同一次导入下连续六轮调试退出后均能收到串口回复。两次异常的原因仍未确定。 |
| 探针自身诊断 | 通过 JTAG 暂停并恢复 ESP32-S3 双核后，USB/IP 连接曾超时。重启同一固件后恢复，原因未定。这次暂停的是探针自身。 |

## 常见问题

| 现象 | 建议先做什么 |
|---|---|
| 构建停在 USB 编号检查 | 核对本地副本、模式、编号格式和非零 VID。双设备须填两个不同的非零 PID，复合设备 PID 留空。编号来源不明时只做离线检查 |
| 看到热点，找不到无线 COM | 检查驱动和 USB 串口绑定。默认模式核对 `1-1`，双设备模式核对 `1-2`。一路已成功时只补导入缺失的一路 |
| 串口打开了，第一帧无回复 | 核对目标是否在运行、无线 COM、DTR、两端波特率、收发交叉接线及目标 RX 上拉。等目标就绪后重试无副作用的查询 |
| 改速失败或改速后乱码 | 确认发送已经完成，选择支持的档位，并核对目标端配置。改速前先读完旧数据 |
| 连发或停读后缺数据 | Windows 下暂停读取后，即使串口工具没有报错，也可能丢字节。请持续读取，重要数据加序号和校验。调试时先逐条发送，核对回复 |
| Keil 断点未命中、下载报错或意外退出 | 停止写入，保存日志，核对目标是否仍停机。下载失败后先读回比对。确认可以安全恢复前，不要直接重试、继续运行或复位。必要时关闭客户端，核对端口后分离并重新导入 |
| 意外断网后连不上 | 暂停写入，核对供电和目标状态。无线恢复后先查 `& $usbip port`，避免重复导入。即使映射自动恢复，也请重新核对设备和目标状态。原 Keil 会话能否续接仍未验证 |

**双设备模式下串口异常断开。** 探针检测到连接错误后会丢弃软件队列里尚未送出的数据，已交给 UART 硬件的字节仍可能发出。先核实目标板实际执行情况，避免重复发送写入命令。若热点连接断开，两路旧会话都会失效。恢复网络后分别核对映射，重新打开所需工具。

建议在可恢复的开发台架上使用。默认模式共用一条 TCP 连接，多笔大写入可能延迟后续调试请求。双设备模式每路各用一条 TCP 连接，仍共用 Wi-Fi 和探针资源，无线应答仍可能延迟。若调试应答积压或错位，请停止发命令，关闭客户端，分离后重新导入。VS Code 配合 pyOCD 的下载记录来自早期固件，本版未复测该流程。[详细记录与复测方法](VALIDATION.md)

## 致谢

感谢以下项目的开发者和贡献者。

- [windowsair/wireless-esp8266-dap](https://github.com/windowsair/wireless-esp8266-dap) 提供了无线调试探针的固件基础。我们在此基础上增加了可与调试接口并用的原生串口透传，并通过 [PR #116](https://github.com/windowsair/wireless-esp8266-dap/pull/116) 向上游贡献了调试接口写入完成长度的修复。
- 感谢 Arm 提供 [CMSIS-DAP 固件参考实现](https://github.com/ARM-software/CMSIS-DAP)。本项目的 CMSIS-DAP 命令处理代码随上述 windowsair 固件一同移植，相关来源和许可见[第三方声明](THIRD_PARTY_NOTICES.md)。
- [vadimgrn/usbip-win2](https://github.com/vadimgrn/usbip-win2) 提供了参考台架使用的 Windows USB/IP 客户端和虚拟 USB 驱动，让电脑通过 Wi-Fi 识别探针的调试接口和串口。
- [cezanne/usbip-win](https://github.com/cezanne/usbip-win) 的 v0.3.5 客户端用于 PR #116 的兼容性对照测试。

## 许可证

本项目沿用上游的 [MIT 许可证](LICENSE)，不附加其他条件。第三方组件保留各自的许可条款，详见[第三方声明](THIRD_PARTY_NOTICES.md)。Windows USB/IP 驱动需单独安装，本仓库不分发驱动。

## 免责声明

本项目按现状提供，不保证适用于特定用途或兼容特定设备。使用前请核对供电、电平、接线、目标设备、固件和擦写范围，备份重要数据并确认可恢复。在适用法律允许的范围内，作者和贡献者不对使用本项目导致的目标板、探针、电脑或其他设备损坏，以及程序或数据丢失等损失承担责任。
