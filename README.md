# Images-to-PDF

一键把文件夹里的图片合并成多页 PDF。Windows 版基于 IrfanView `/multipdf`；Linux 版自带 PDF 写出器，**JPEG/PNG 字节直通、零重编码**。

Turn image folders into multi-page PDFs. The Windows build drives IrfanView's `/multipdf`; the Linux build writes the PDF itself and embeds JPEG/PNG bytes as-is, with no re-encoding at all.

## Features / 功能特性

- 📁 **一拖一按** — 拖入图片文件夹，按 Enter 自动转换
- 🗂️ **批量模式** — 拖入含多个子文件夹的父文件夹（如剧集），每个子文件夹各生成一个 PDF
- ♻️ **持续运行** — 处理完一个文件夹窗口不关闭，可继续拖入下一个
- 🛡️ **容错** — 单个文件夹失败不中断其余处理
- 🔢 **自然排序** — `2.jpg` 排在 `10.jpg` 之前
- ⚡ **并行处理** — 批量转换多线程并行（Windows 默认 16，Linux 默认 `min(8, CPU 数)`）
- 📊 **TUI 进度网格** — 实时方格进度 + 百分比 + ETA 预估
- 🗜️ **体积可控** — Windows 版自动把 PDF 插件切到 JPEG 压缩（**1.1 倍**，IrfanView 默认 Flate 会膨胀 **4~17 倍**）；Linux 版直接嵌入原始字节（**1.00 倍**，画质零损失）
- 🔧 **智能探测** — 5 种策略自动定位 IrfanView
- 📦 **便携模式** — 免安装 IrfanView，自动下载官方包到临时缓存（退出即清）
- 🧯 **不吞错误** — 输出重定向到管道/日志时也不因 emoji 崩溃；临时文件在超时后同样会清理

## Supported formats / 支持格式

`jpg` `jpeg` `png` `bmp` `tif` `tiff` `gif` `webp` `jfif` `avif` `heic`

Linux 版对 **JPEG / PNG** 完全零重编码（纯标准库即可）；其余格式用 Pillow 转 8 位 PNG 后同样按直通嵌入。**EXIF 方向、DPI、RGBA 透明通道**都会被正确保留。

## Requirements / 环境要求

**Windows 版：**

- **Windows** 10+
- **Python 3.7+**（仅标准库，无需 pip install；已在 3.14 上验证）
- **IrfanView 64** + 官方 **PDF 插件**（`Plugins/PDF.dll`）— 或用便携模式自动获取

**Linux 版：**

- **Linux / macOS** + **Python 3.7+**
- **Pillow 可选** — 只处理 JPEG/PNG 时完全不需要；装了才能读 WebP/BMP/TIFF/GIF/AVIF 等

## Quick Start / 快速开始

**Windows：**

```bat
git clone https://github.com/haizhiya233/Images-to-PDF.git
cd Images-to-PDF

:: 方式一：已装 IrfanView，直接运行
python folder_to_pdf.py

:: 方式二：免安装 IrfanView（自动下载官方便携包）
python launcher.py
```

**Linux / macOS：**

```bash
git clone https://github.com/haizhiya233/Images-to-PDF.git
cd Images-to-PDF

python3 folder_to_pdf_linux.py ~/漫画/第01卷
```

不带参数运行则进入交互模式：把图片文件夹拖进窗口（或粘贴路径），按 **Enter** 开始；两版行为一致。

## Usage / 使用方法

**单文件夹** — 拖入含图片的文件夹 → 生成同名 PDF。

**批量模式** — 拖入含子文件夹的父文件夹 → 每个子文件夹各生成一个 PDF，实时显示进度网格：

```
检测到 80 个子文件夹，开始批量处理...
进度：42/80 (52.5%) ETA: 120s
✅ ✅ ✅ ✅ ✅ ✅ ✅ ✅
✅ ✅ ❌ ✅ ✅ ✅ ✅ ✅
⏳ ⏳ ⏳ ⏳ ⏳ ⏳ ⏳ ⏳
批量处理完成：成功 78 个，失败 2 个。
```

**连续处理** — 窗口不关闭，可继续拖入下一个文件夹；输入 `exit`/`q`、`Ctrl+C` 或关闭窗口退出。

**直接传路径** — `python folder_to_pdf.py "D:\MyFolder"`

### Linux 版命令行

```bash
python3 folder_to_pdf_linux.py                          # 交互模式
python3 folder_to_pdf_linux.py ~/漫画/第01卷             # 转换单个文件夹
python3 folder_to_pdf_linux.py ~/漫画 --batch            # 每个子文件夹各一个 PDF
python3 folder_to_pdf_linux.py ~/图 -o ~/out/a.pdf       # 指定输出文件
python3 folder_to_pdf_linux.py ~/图 -d ~/out             # 指定输出目录
python3 folder_to_pdf_linux.py ~/图 --page a4            # 每页 A4 等比居中
python3 folder_to_pdf_linux.py ~/图 --page raw           # 1 像素 = 1 pt
python3 folder_to_pdf_linux.py ~/图 --dry-run            # 只列出会转换哪些文件
python3 folder_to_pdf_linux.py ~/图 --overwrite          # 覆盖同名 PDF（默认自动改名）
python3 folder_to_pdf_linux.py ~/图 -j 4                 # 批量并发数
```

页面尺寸三种模式：

| `--page` | 效果 | 适用 |
|---|---|---|
| `dpi`（默认） | 按图片自带 DPI 换算物理尺寸（300 DPI 的页 = 真实 6.6×10 英寸） | 打印、阅读器按原尺寸显示 |
| `a4` | 等比缩放居中放进 A4 | 统一纸张，适合打印装订 |
| `raw` | 1 像素 = 1 pt | 需要精确像素定位时 |

## PDF 体积 / Output Size

### Windows 版（IrfanView 插件）

IrfanView 的 PDF 插件默认用 **Flate 无损**压缩：它会把每张 JPEG 解码成裸 RGB 再用
zlib 重新压缩。对漫画这类网点/线条素材几乎压不动，于是输出比源图大 4~17 倍，
**画质却毫无提升**。

本工具在每次运行前自动写入一份 IrfanView 配置（`i_view64.ini` 的 `[PDF]` 节），
把压缩方式改成 JPEG，并通过官方 `/ini=` 开关让 IrfanView 读取它：

| `PDF_COMPRESSION` | 实际压缩方式 | 相对源图体积 |
|---|---|---|
| 1 | Flate 无损（IrfanView 默认，不建议） | 4.6x |
| **2（默认）** | **JPEG q95** | **1.14x** |
| 3 | JPEG q80 | 0.89x |
| 4 | JPEG q65 | 0.79x |
| 5 | JPEG q40 | 0.44x |

> 实测数据（1988×3057、q80 的漫画页，源图 1.10 MB）：Flate 输出 5.07 MB，
> q95 输出 1.25 MB。**q95 与 Flate 的像素完全相同**，省下的体积纯属编码方式优化。
> 调到 3~5 会更小，但会引入一次可见的有损重编码。

配置写在脚本旁的 `.irfanview_ini/` 目录，**不需要管理员权限**，也不会改动
`Program Files` 里的 IrfanView 安装。

### Linux 版（字节直通）

Linux 版**完全不重新编码**，输出体积约等于源图之和（实测 1.003x）：

| 输入 | 处理方式 | 相对源图 |
|---|---|---|
| JPEG | `/DCTDecode` 原字节直通 | **1.00x**（逐字节相同） |
| PNG（8 位、非隔行） | IDAT 原样嵌入 + `/Predictor 15` | **1.00x** |
| PNG（RGBA / 灰度+A） | 拆成 base + `/SMask` 两条流 | **1.00x** |
| WebP / BMP / TIFF / GIF / 16 位 PNG / CMYK | Pillow 转 8 位 PNG 后直通 | 视格式而定 |

速度参考（本机实测）：60 张 1200×1700 JPEG（27 MB）合成耗时 **0.07 秒**；
20 张 1000×1400 RGBA PNG（108 MB）耗时 **3.1 秒**。

## Configuration / 配置

**Windows 版** — 编辑 `folder_to_pdf.py` 顶部常量：

```python
OUTPUT_DIR = Path.home() / "Desktop" / "PDF_Output"  # 输出目录（默认桌面，可改）
MAX_WORKERS = 16                  # 批量并行线程数（默认 16）
GRID_WIDTH = 8                    # TUI 网格每行方格数
PDF_COMPRESSION = 2               # PDF 压缩：1=Flate 2=q95 3=q80 4=q65 5=q40
PDF_INI_DIR = Path(__file__).parent / ".irfanview_ini"   # IrfanView 配置目录
CMD_LENGTH_LIMIT = 3800           # 命令行超过此长度就改用临时文件列表
```

> `CMD_LENGTH_LIMIT` 平时不用动。图片路径总长超过它就自动回退到写一份临时
> 文件列表（`filelist=`）并把路径逐行写进去，因此**路径再长、中文再多也能处理**。
> 3800 是保守值，离 `cmd.exe` 的 8191 上限留了足够余量。

**Linux 版** — 编辑 `folder_to_pdf_linux.py` 顶部常量，或直接用命令行参数覆盖：

```python
OUTPUT_DIR = Path.home() / "PDF_Output"   # 默认输出目录（-d 可覆盖）
MAX_WORKERS = min(8, os.cpu_count())      # 批量并发数（-j 可覆盖）
GRID_WIDTH = 8                            # 进度网格每行方格数
PAGE_MODE = "dpi"                         # dpi / a4 / raw（--page 可覆盖）
```

## Portable Mode / 便携模式

`launcher.py` 自动从官方 `irfanview.info` 下载 IrfanView-64 便携包 + PDF 插件，解压到 `%TEMP%` 缓存后运行；**退出时自动清理缓存，不占磁盘**。

```bat
python launcher.py               # 下载(如需) + 运行
python launcher.py --update      # 强制重新下载最新版
python launcher.py --download-only  # 只下载缓存，不运行
python launcher.py --keep-cache  # 保留缓存（默认退出即清）
python launcher.py --cleanup     # 手动清理缓存
```

- 仅从官方域名下载，已登记版本默认 SHA-256 校验；未登记版本需先补哈希或显式使用 `--no-verify`
- 首次运行需联网（~30MB）；`folder_to_pdf.py` 则使用本机已装的 IrfanView

## Tests / 测试

```bash
python -m unittest test_folder_to_pdf -v   # 41 个测试（Windows 版）
python -m unittest test_linux -v           # 88 个测试（Linux 版）
```

两个测试套件都不依赖 IrfanView，Linux / WSL 上同样可以运行（Windows 版的真实转换仍仅限 Windows）。
Linux 版测试覆盖 PNG 解析/反过滤/alpha 拆分、JPEG EXIF、几何换算、PDF 结构、
原子落盘、并发调度与 CLI 行为；需要 Pillow 的用例会自动跳过。

## License / 许可证

MIT — see `LICENSE`. IrfanView 由其官方分发，本项目仅调用其命令行，不重新分发其二进制。
