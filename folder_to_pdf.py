#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把文件夹内的图片合并成一个多页 PDF（使用 IrfanView）— TUI 版本。

使用方法：
  1. 双击本脚本（或命令行运行）。
  2. 控制台提示时，把图片文件夹拖进窗口，按 Enter。
  3. 脚本自动收集该文件夹的图片，按文件名自然排序，
     然后调用 IrfanView 的 /multipdf 生成一个多页 PDF，保存到 OUTPUT_DIR。

两种模式：
  - 文件夹直接含图片：生成单个 PDF（以该文件夹名命名）。
  - 文件夹含子文件夹（且子文件夹有图片）：批量模式，美观 TUI 显示进度。

特色：
  - 每个任务用方格表示，支持 ✅/❌/⏳ 三种状态
  - 百分比进度条实时更新
  - 彩色输出（支持 Windows 10+）
  - 处理完成后窗口不会关闭，可继续拖入其他文件夹

修改输出目录：编辑下方 OUTPUT_DIR 常量即可。
依赖：Windows + 已安装 IrfanView 64（含 PDF 插件）+ Python 3。
"""

from pathlib import Path
import subprocess
import sys
import os
import re
import tempfile
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import time

# ================= 用户可修改区 =================

# PDF 输出目录（默认当前用户桌面的 PDF_Output，可改成任意绝对路径）
OUTPUT_DIR = Path.home() / "Desktop" / "PDF_Output"

# 批量转换的并行线程数
MAX_WORKERS = 16

# TUI 进度网格每行显示多少个方格
GRID_WIDTH = 8

# PDF 压缩档位：1=Flate 无损（IrfanView 默认，体积大）  2=q95  3=q80  4=q65  5=q40
PDF_COMPRESSION = 2

# IrfanView 配置目录（存放 i_viewNN.ini，通常无需改动）
PDF_INI_DIR = Path(__file__).parent / ".irfanview_ini"

# 命令行长度上限：超过就改用 filelist= 临时文件传图片列表。
# cmd.exe 的实际上限是 8191 字符，这里留足余量（长路径 + 中文路径 + 转义）。
CMD_LENGTH_LIMIT = 3800

# ===============================================


# PDF_COMPRESSION 取值 -> 展示名称（供 convert_folder 打印当前档位）
PDF_COMPRESSION_LABELS = {
    1: "Flate 无损（体积大）",
    2: "JPEG q95",
    3: "JPEG q80",
    4: "JPEG q65",
    5: "JPEG q40",
}

# 支持的图片扩展名（小写，忽略大小写）
IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff",
    ".gif", ".webp", ".jfif", ".avif", ".heic",
}

# 全局 IrfanView 路径缓存（避免重复探测）
_irfanview_cache = None
_irfanview_lock = threading.Lock()
_irfanview_override = None

# 任务状态枚举
class TaskStatus:
    PENDING = "⏳"  # 等待中
    SUCCESS = "✅"  # 成功
    FAILED = "❌"   # 失败


def set_irfanview_override(path):
    """外部设置 IrfanView 可执行文件的偏好路径（便携版用），可传 None 清除。

    同时作废已缓存的探测结果，否则改路径后 resolve_irfanview() 仍会返回旧缓存。
    """
    global _irfanview_override, _irfanview_cache
    _irfanview_override = str(path) if path else None
    _irfanview_cache = None


def _setup_console():
    """让控制台输出在非 UTF-8 代码页下也不会因 emoji 崩溃。

    交互式 cmd 窗口下 Python 走 WriteConsoleW，emoji 正常显示；但输出被重定向到
    管道/文件时（被别的工具调用、日志重定向），流会按系统代码页编码，中文环境下
    就是 GBK —— 打印 ⏳/✅/❌/✓ 会抛 UnicodeEncodeError，把真正的错误信息盖掉。
    这里把 errors 放宽为 replace：宁可丢一个 emoji，也不能吞掉错误原因。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def _safe_print(text):
    """打印含 emoji 的状态行；即便调用方没走 main()（被导入、被测试直接调用）也不会崩。

    stdout 为 None 时（pythonw / 无控制台的 .pyw 启动）print 抛 AttributeError 而非
    UnicodeEncodeError，一并吞掉——工具本身不依赖控制台。
    """
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(enc, "replace").decode(enc, "replace"))
    except AttributeError:
        pass


def natural_key(name):
    """自然排序键：让 '2.jpg' 排在 '10.jpg' 前面。"""
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", str(name))
    ]


def ini_encoding() -> str:
    """返回写入 INI 文件的编码：Windows 上优先 mbcs，否则回退到系统默认编码。"""
    try:
        import codecs
        codecs.lookup("mbcs")
        return "mbcs"
    except LookupError:
        return sys.getdefaultencoding()


def resolve_irfanview():
    """定位 i_view64.exe（或 i_view32.exe），返回 Path，找不到则抛 RuntimeError。
    
    首次调用会探测并缓存结果，后续调用直接返回缓存，避免重复的注册表查询和 PowerShell 调用。
    """
    global _irfanview_cache
    
    # 检查缓存（快速路径，无锁）
    if _irfanview_cache is not None:
        return _irfanview_cache
    
    # 线程安全的初始化
    with _irfanview_lock:
        # 再次检查（防止多线程间的竞态）
        if _irfanview_cache is not None:
            return _irfanview_cache
        
        # 外部覆盖优先（便携版）
        if _irfanview_override:
            p = Path(_irfanview_override)
            if p.exists():
                _irfanview_cache = p
                return p
        
        exe_name = "i_view64.exe"
        
        # 1. 解析 .lnk（最可靠，IrfanView 可能装在非标准位置）
        lnk = Path(r"C:\Users\Public\Desktop\IrfanView 64.lnk")
        if lnk.exists():
            try:
                ps = (
                    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('"
                    + str(lnk) + "'); $s.TargetPath"
                )
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True, text=True, timeout=15,
                )
                target = res.stdout.strip()
                if target:
                    p = Path(target)
                    if p.exists():
                        _irfanview_cache = p
                        return p
            except Exception:
                pass
        
        # 2. 3. 常见安装目录
        for cand in [
            Path(r"C:\Program Files\IrfanView\i_view64.exe"),
            Path(r"C:\Program Files (x86)\IrfanView\i_view32.exe"),
        ]:
            if cand.exists():
                _irfanview_cache = cand
                return cand
        
        # 4. PATH
        for name in ("i_view64.exe", "i_view32.exe"):
            found = shutil.which(name)
            if found:
                p = Path(found)
                _irfanview_cache = p
                return p
        
        # 5. 注册表
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\IrfanView") as k:
                install_dir = winreg.QueryValueEx(k, "InstallDir")[0]
            p = Path(install_dir) / exe_name
            if p.exists():
                _irfanview_cache = p
                return p
        except Exception:
            pass
        
        raise RuntimeError(
            "找不到 IrfanView！请确认已安装 IrfanView 64（含 PDF 插件）。\n"
            "可尝试手动指定路径：修改 resolve_irfanview() 直接返回 Path(r'完整路径\\i_view64.exe')。"
        )


def check_pdf_plugin(irfan_dir):
    """检查 PDF 插件 PDF.dll 是否存在，缺失则抛 RuntimeError。"""
    dll = Path(irfan_dir) / "Plugins" / "PDF.dll"
    if not dll.exists():
        raise RuntimeError(
            "缺少 IrfanView 的 PDF 插件（PDF.dll）！\n"
            "请到 https://www.irfanview.net/main_plugins.htm 下载并安装官方的 PDF 插件包，"
            "确保 Plugins 目录下有 PDF.dll。"
        )


def apply_pdf_compression(irfan: Path) -> Path:
    """生成 IrfanView PDF 插件的 INI 配置，设置 JPEG 压缩等级。

    将 INI 写入 PDF_INI_DIR，文件名与 IrfanView 可执行文件同名（i_view64.ini 或 i_view32.ini）。
    使用临时文件 + os.replace 实现原子写入，避免并发读取到不完整文件。
    """
    PDF_INI_DIR.mkdir(parents=True, exist_ok=True)
    if PDF_COMPRESSION not in PDF_COMPRESSION_LABELS:
        # 非法值会被原样写进 INI，插件行为未定义，不如尽早报错。
        raise ValueError(
            f"PDF_COMPRESSION={PDF_COMPRESSION} 无效，可选值："
            + "、".join(f"{k}={v}" for k, v in sorted(PDF_COMPRESSION_LABELS.items()))
        )
    ini = PDF_INI_DIR / f"{irfan.stem}.ini"
    tmp = ini.with_name(ini.name + ".tmp")
    body = (
        "[PDF]\r\n"
        f"ComprColor={PDF_COMPRESSION}\r\n"
        f"ComprGray={PDF_COMPRESSION}\r\n"
        f"ComprBW={PDF_COMPRESSION}\r\n"
    )
    enc = ini_encoding()
    with open(tmp, "w", encoding=enc, newline="") as f:
        f.write(body)
    os.replace(tmp, ini)
    return ini


def collect_images(folder):
    """收集 folder 顶层（不递归）的图片文件，返回按自然序排序的 Path 列表。"""
    if not folder.is_dir():
        raise ValueError(f"不是有效的文件夹：{folder}")
    imgs = [
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    ]
    if not imgs:
        raise ValueError(f"文件夹中没有找到支持的图片：{folder}")
    imgs.sort(key=lambda p: natural_key(p.name))
    return imgs


def build_multipdf_cmd(irfan, output_pdf, image_paths, limit=CMD_LENGTH_LIMIT):
    """构建 IrfanView /multipdf 命令行整串（用于 shell=True 调用）。

    命令行总长超过 limit 时，回退到写临时 ANSI 编码文件列表（filelist=）。
    返回 (cmd_string, temp_listfile_or_None)。
    """
    ini_opt = f'/ini="{PDF_INI_DIR}"'
    quoted = ",".join(f'"{p}"' for p in image_paths)
    direct = f'/multipdf=("{output_pdf}",{quoted})'
    cmd = f'"{irfan}" {direct} {ini_opt} /cmdexit'
    if len(cmd) <= limit:
        return cmd, None

    # 回退到 filelist
    enc = ini_encoding()

    fd, tmp_path = tempfile.mkstemp(suffix=".txt", prefix="irfan_pdf_")
    os.close(fd)
    win_path = tmp_path.replace("/", "\\")
    with open(tmp_path, "w", encoding=enc) as f:
        for p in image_paths:
            f.write(str(p).replace("/", "\\") + "\n")
    cmd = f'"{irfan}" /multipdf=("{output_pdf}",filelist="{win_path}") {ini_opt} /cmdexit'
    return cmd, tmp_path


def prompt_folder():
    """提示并读取拖入的文件夹路径。

    stdin 已到 EOF 时（管道输入、`< /dev/null`、无控制台启动）input() 抛 EOFError。
    这里把它当作"用户要退出"处理：否则 main() 的 while 循环会每轮抛一次、
    打印一次错误再继续，变成死循环刷屏。
    """
    try:
        raw = input("请把【图片文件夹】拖到此窗口，然后按 Enter 开始：").strip().strip('"')
    except EOFError:
        return None
    if not raw:
        return None
    if raw.lower() in ("exit", "quit", "q"):
        return None
    return raw


def convert_single_folder(folder, irfan):
    """把单个文件夹转成 PDF，返回生成的 PDF 路径或 None（失败时打印错误原因）。

    批量模式下每个任务只对应网格里的一个方格，但只画 ❌ 无法排查问题，
    因此失败时额外打印一行原因（超时 / 路径过长 / 返回码非 0 等）。
    """
    tmp_list = None
    try:
        images = collect_images(folder)

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        output_pdf = OUTPUT_DIR / f"{folder.name}.pdf"

        # 删除旧文件，避免 IrfanView 失败时把旧 PDF 误判为本次成功。
        if output_pdf.exists():
            output_pdf.unlink()

        cmd, tmp_list = build_multipdf_cmd(irfan, output_pdf, images)

        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=600)

        if result.returncode == 0 and output_pdf.exists() and output_pdf.stat().st_size > 0:
            return output_pdf

        stderr = (result.stderr or "").strip()[-200:]
        reason = f"返回码 {result.returncode}" + (f"：{stderr}" if stderr else "")
        if result.returncode == 0:
            reason = "IrfanView 返回成功但没有生成 PDF（检查 PDF 插件是否可用）"
        _safe_print(f"❌ {folder.name}：{reason}")
        return None
    except Exception as e:
        _safe_print(f"❌ {folder.name}：{e}")
        return None
    finally:
        if tmp_list:
            try:
                os.unlink(tmp_list)
            except OSError:
                pass


def subfolders_with_images(folder):
    """返回 folder 下含图片的子文件夹，按自然序排序。"""
    subs = [
        p for p in folder.iterdir()
        if p.is_dir() and any(x.is_file() and x.suffix.lower() in IMAGE_EXTS for x in p.iterdir())
    ]
    subs.sort(key=lambda p: natural_key(p.name))
    return subs


class TUIProgressGrid:
    """TUI 进度网格：显示每个任务的状态方格。"""
    
    def __init__(self, total, grid_width=GRID_WIDTH):
        self.total = total
        self.grid_width = grid_width
        self.results = [TaskStatus.PENDING] * total
        self.start_time = time.time()
    
    def update(self, index, status):
        """更新第 index 个任务的状态。"""
        self.results[index] = status
    
    def render(self):
        """渲染进度网格。"""
        # 计算进度
        completed = sum(1 for r in self.results if r != TaskStatus.PENDING)
        percent = (completed / self.total) * 100
        elapsed = time.time() - self.start_time
        
        # 预计剩余时间
        if completed > 0 and completed < self.total:
            avg_time = elapsed / completed
            remaining = (self.total - completed) * avg_time
            eta = f" ETA: {int(remaining)}s"
        elif completed == self.total:
            eta = " ✓ 完成！"
        else:
            eta = ""
        
        _safe_print(f"\n进度：{completed}/{self.total} ({percent:.1f}%){eta}")
        print("-" * (self.grid_width * 2 + 5))
        
        # 绘制网格（含 ✅/❌/⏳，必须走 _safe_print：重定向到 GBK 管道时不会崩）
        for i in range(0, self.total, self.grid_width):
            row = self.results[i:i + self.grid_width]
            _safe_print(" ".join(f"{status}" for status in row))
        
        print("-" * (self.grid_width * 2 + 5))


def convert_folder_batch(folder, irfan):
    """批量模式：并行处理所有子文件夹，使用 TUI 网格显示进度。"""
    subdirs = subfolders_with_images(folder)
    if not subdirs:
        return
    
    print(f"\n检测到 {len(subdirs)} 个子文件夹，开始批量处理...")
    print(f"并行线程数：{MAX_WORKERS}\n")
    
    # 创建 TUI 网格
    grid = TUIProgressGrid(len(subdirs), grid_width=GRID_WIDTH)
    
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {}
        for i, sub in enumerate(subdirs):
            future = executor.submit(convert_single_folder, sub, irfan)
            futures[future] = i
        
        for future in as_completed(futures):
            idx = futures[future]
            try:
                result = future.result()
                status = TaskStatus.SUCCESS if result else TaskStatus.FAILED
            except Exception:
                status = TaskStatus.FAILED
            
            grid.update(idx, status)
            grid.render()
    
    # 统计结果
    success = sum(1 for r in grid.results if r == TaskStatus.SUCCESS)
    failed = sum(1 for r in grid.results if r == TaskStatus.FAILED)
    
    _safe_print(f"\n✓ 批量处理完成：成功 {success} 个，失败 {failed} 个。")


def convert_folder(raw):
    """把文件夹转成 PDF。两种模式：单个或批量。"""
    folder = Path(raw)
    try:
        if not folder.exists():
            raise ValueError(f"文件夹不存在：{folder}")
        if not folder.is_dir():
            raise ValueError(f"路径不是文件夹：{folder}")

        # 只探测一次 IrfanView（后续调用直接返回缓存）
        irfan = resolve_irfanview()
        _safe_print(f"\n✓ IrfanView: {irfan}")
        check_pdf_plugin(irfan.parent)
        ini_path = apply_pdf_compression(irfan)
        label = PDF_COMPRESSION_LABELS.get(PDF_COMPRESSION, f"未知({PDF_COMPRESSION})")
        _safe_print(f"✓ PDF 压缩已设置：{label} (INI: {ini_path})")

        subdirs = subfolders_with_images(folder)
        if subdirs:
            # 批量模式只处理子文件夹；若父文件夹顶层也有图片，它们不会进入任何 PDF。
            # 静默丢弃会让用户以为全部转完了，这里明确提示。
            top_images = [
                p for p in folder.iterdir()
                if p.is_file() and p.suffix.lower() in IMAGE_EXTS
            ]
            if top_images:
                _safe_print(
                    f"⚠ 注意：本文件夹顶层还有 {len(top_images)} 张图片，"
                    "批量模式只处理子文件夹，这些图片将被跳过。"
                )
                print("   如需转换，请单独拖入一个只含这些图片的文件夹。")
            convert_folder_batch(folder, irfan)
            return

        # 单个文件夹模式
        print("\n处理单个文件夹...")
        images = collect_images(folder)
        print(f"找到 {len(images)} 张图片，正在生成 PDF ...")

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        output_pdf = OUTPUT_DIR / f"{folder.name}.pdf"

        # 与批量模式一致，避免失败时沿用旧 PDF。
        if output_pdf.exists():
            output_pdf.unlink()

        cmd, tmp_list = build_multipdf_cmd(irfan, output_pdf, images)

        print("正在调用 IrfanView 生成 PDF ...")
        try:
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=600)
        finally:
            # 超时/异常时也要清掉临时列表文件（与批量模式保持一致）。
            if tmp_list:
                try:
                    os.unlink(tmp_list)
                except OSError:
                    pass

        if result.returncode == 0 and output_pdf.exists() and output_pdf.stat().st_size > 0:
            _safe_print("\n✅ 生成成功！")
            print(f"   输出文件：{output_pdf}")
            print(f"   页数（图片数）：{len(images)}")
        else:
            stderr = (result.stderr or "")[-400:]
            _safe_print(f"\n❌ 生成失败：{stderr}")

    except Exception as e:
        _safe_print(f"\n❌ 出错了：{e}")


def main():
    import argparse
    _setup_console()
    parser = argparse.ArgumentParser(description="图片合并成 PDF 工具（TUI 版本）")
    parser.add_argument("--irfanview-path", help="指定 i_view64.exe 路径")
    parser.add_argument("folder", nargs="?", help="直接传入文件夹路径")
    args = parser.parse_args()

    if args.irfanview_path:
        set_irfanview_override(args.irfanview_path)

    # 启用 Windows 10+ 的 ANSI 颜色支持
    if sys.platform == "win32":
        os.system("mode con: cols=120 lines=40")

    print("=" * 50)
    print("图片合并成 PDF 工具 (TUI 版本)")
    print("=" * 50)
    print("处理完成后窗口不会关闭，可继续拖入其他文件夹。")
    print("输入 exit / quit / q 或直接关闭窗口即可退出。")

    while True:
        try:
            print("-" * 50)
            if args.folder:
                raw = args.folder
                args.folder = None
            else:
                raw = prompt_folder()
                if raw is None:
                    print("已退出。")
                    break
            
            convert_folder(raw)
        
        except KeyboardInterrupt:
            print("\n已退出。")
            break
        except Exception as e:
            _safe_print(f"\n❌ 出错：{e}")


if __name__ == "__main__":
    main()
