#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把文件夹内的图片合并成一个多页 PDF —— Linux 版。

与 Windows 版（folder_to_pdf.py）的区别：
  Windows 版依赖 IrfanView 的 /multipdf，而它的 PDF 插件会把每张 JPEG
  解码成裸 RGB 再用 Flate 压一遍，漫画/截图素材体积膨胀 4~17 倍。
  Linux 上没有 IrfanView，本版本自己拼 PDF 容器（见 pdf_writer.py）：

  - JPEG → /DCTDecode 字节直通，零重编码，体积 = 源图之和
  - PNG  → IDAT 原样嵌入（/FlateDecode + /Predictor 15），同样零重编码
  - 其余格式（WebP/BMP/TIFF/GIF/AVIF/16 位 PNG…）→ 用 Pillow 转 8 位 PNG
  - 纯标准库即可处理 JPEG/PNG；只有边缘格式需要 Pillow（可选依赖）

用法：
  python3 folder_to_pdf_linux.py                       # 交互：拖入/粘贴文件夹
  python3 folder_to_pdf_linux.py ~/图片/第01卷          # 直接转换
  python3 folder_to_pdf_linux.py ~/漫画 --batch         # 批量：每个子文件夹一个 PDF
  python3 folder_to_pdf_linux.py ~/图 -o ~/out/x.pdf    # 指定输出文件
  python3 folder_to_pdf_linux.py ~/图 --page a4         # A4 等比居中
  python3 folder_to_pdf_linux.py ~/图 --dry-run         # 只预览不转换
"""

from pathlib import Path
import argparse
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed

import pdf_writer

# ================= 用户可修改区 =================

# 默认输出目录
OUTPUT_DIR = Path.home() / "PDF_Output"

# 批量模式的并行线程数（PDF 合成是 IO + zlib，4~8 足够；
# 再高只会抢磁盘，实际不会更快）
MAX_WORKERS = min(8, (os.cpu_count() or 4))

# 进度网格每行方格数
GRID_WIDTH = 8

# 页面尺寸模式："dpi"（按图片自带 DPI）/ "a4"（A4 等比居中）/ "raw"（1px=1pt）
PAGE_MODE = "dpi"

# ===============================================

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff",
    ".gif", ".webp", ".jfif", ".avif", ".heic", ".heif",
}


class TaskStatus:
    PENDING = "⏳"
    OK = "✅"
    FAIL = "❌"


# ============================ 基础工具 ============================

def _setup_console():
    """放宽 stdout/stderr 的编码错误策略。

    重定向到文件/管道时，zh_CN 环境默认用 GBK 编码，遇到 ✅/❌ 会抛
    UnicodeEncodeError；而且这异常常常发生在 except 块里，会把真正的
    错误信息盖掉。这里统一改成 backslashreplace，永远不因输出而崩。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass


def _safe_print(text=""):
    """打印状态行（可能含 emoji），失败时降级为纯文本，绝不抛异常。"""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        try:
            print(text.encode("ascii", "backslashreplace").decode("ascii"), flush=True)
        except Exception:
            pass
    except (BrokenPipeError, ValueError):
        pass


def natural_key(name):
    """自然排序键：数字段按数值比较（'2' 排在 '10' 前），字母忽略大小写。"""
    parts = re.split(r"(\d+)", str(name))
    return [int(p) if p.isdigit() else p.lower() for p in parts]


def _display_width(text):
    """终端显示宽度：CJK 全角字符占 2 列。"""
    w = 0
    for ch in text:
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def human_size(n):
    """字节数 → 人类可读（与 ls -h 一致的十进制单位）。"""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1000.0
    return "%.1f TB" % n


# ============================ 图片收集 ============================

def collect_images(folder):
    """收集 folder 顶层的图片（不递归），自然排序。

    只扫顶层是刻意设计：子目录由批量模式单独处理，
    混在一起会让页序变得难以预料。
    """
    folder = Path(folder)
    if not folder.is_dir():
        return []
    files = [
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS and not p.name.startswith(".")
    ]
    return sorted(files, key=lambda p: natural_key(p.name))


def subfolders_with_images(folder):
    """返回含图片的直接子目录（自然排序），用于批量模式。"""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    subs = []
    for p in folder.iterdir():
        if p.is_dir() and not p.name.startswith("."):
            if collect_images(p):
                subs.append(p)
    return sorted(subs, key=lambda p: natural_key(p.name))


def _safe_stem(name):
    """把文件夹名变成安全的文件名（保留中文，只清理路径分隔符等）。"""
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name)).strip(" .")
    return stem or "output"


def _unique_path(path):
    """目标已存在时追加 (2)、(3)… 避免覆盖已有 PDF。"""
    path = Path(path)
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    i = 2
    while True:
        candidate = parent / ("%s (%d)%s" % (stem, i, suffix))
        if not candidate.exists():
            return candidate
        i += 1


# ============================ 进度网格 ============================

class ProgressGrid:
    """批量模式的行内进度网格：每完成一个任务就原地重绘。

    只在 TTY 上重绘（\\r 回到行首）；重定向到文件时改为逐行输出，
    否则日志里会是一堆互相覆盖的乱码。
    """

    def __init__(self, names, width=GRID_WIDTH, stream=None):
        self.names = list(names)
        self.width = max(1, width)
        self.stream = stream or sys.stdout
        self.results = [TaskStatus.PENDING] * len(self.names)
        self.errors = {}
        self.started = time.monotonic()
        self.tty = getattr(self.stream, "isatty", lambda: False)()
        self._lines = 0
        self._render()

    def set(self, idx, status, error=None):
        self.results[idx] = status
        if error:
            self.errors[idx] = error
        self._render()

    def _bar(self, done, total, cells=24):
        filled = 0 if total == 0 else int(cells * done / total)
        return "█" * filled + "░" * (cells - filled)

    def _eta(self, done, total):
        if done == 0:
            return "--:--"
        elapsed = time.monotonic() - self.started
        remain = elapsed / done * (total - done)
        m, s = divmod(int(remain), 60)
        return "%02d:%02d" % (m, s)

    def _render(self):
        total = len(self.names)
        done = sum(1 for r in self.results if r != TaskStatus.PENDING)
        ok = self.results.count(TaskStatus.OK)
        fail = self.results.count(TaskStatus.FAIL)
        pct = 0 if total == 0 else done * 100 // total

        lines = [
            "进度 %s %3d%%  (%d/%d)  ✅%d  ❌%d  剩余 %s"
            % (self._bar(done, total), pct, done, total, ok, fail, self._eta(done, total))
        ]
        for start in range(0, total, self.width):
            row = self.results[start:start + self.width]
            label = "  ".join("%s%02d" % (r, start + i + 1) for i, r in enumerate(row))
            lines.append("  " + label)

        if self.tty:
            if self._lines:
                self.stream.write("\x1b[%dA" % self._lines)
            for line in lines:
                self.stream.write("\x1b[2K" + line + "\n")
            self.stream.flush()
            self._lines = len(lines)
        else:
            # 非 TTY：只在全部完成时打印一次汇总，避免刷屏
            if done == total:
                self.stream.write(lines[0] + "\n")
                self.stream.flush()

    def summary(self):
        """收尾：把失败项的原因逐条打印出来。"""
        for idx in sorted(self.errors):
            _safe_print("  ❌ %s：%s" % (self.names[idx], self.errors[idx]))


# ============================ 转换核心 ============================

def convert_one(folder, output_pdf, page=PAGE_MODE, quiet=False):
    """把一个文件夹的图片合成一个 PDF。返回 build_pdf 的结果 dict。

    失败时抛 pdf_writer.PageError / OSError / ValueError，由调用方处理。
    """
    images = collect_images(folder)
    if not images:
        raise ValueError("文件夹内没有图片")

    if not quiet:
        _safe_print("  → %s（%d 张图）" % (Path(output_pdf).name, len(images)))

    result = pdf_writer.build_pdf(
        images, output_pdf, page=page,
        title=Path(folder).name,
    )
    if not quiet:
        _safe_print(
            "  ✅ %s  %d 页  %s（直通 %d / 转码 %d）"
            % (Path(output_pdf).name, result["pages"],
               human_size(result["size"]), result["passthrough"], result["transcoded"])
        )
    return result


def convert_folder(folder, output_dir=None, page=PAGE_MODE, batch=False,
                   overwrite=False, dry_run=False):
    """转换一个文件夹。

    - 有含图片的子目录（或显式 batch=True）→ 每个子目录一个 PDF
    - 否则 → 该文件夹自己一个 PDF

    返回 (成功的 [(文件夹, PDF 路径, 结果)], 失败的 [(文件夹, 错误信息)])。
    """
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise NotADirectoryError("不是文件夹：%s" % folder)

    out_dir = Path(output_dir).expanduser() if output_dir else OUTPUT_DIR

    subs = subfolders_with_images(folder)
    top_images = collect_images(folder)

    jobs = []  # (源文件夹, 输出 PDF 路径)
    # 有含图片的子目录就进批量（与 Windows 版一致）：父目录顶层的图片
    # 单独成册会打乱页序，所以只告警、不参与
    if batch or subs:
        if not subs:
            raise ValueError("批量模式需要至少一个含图片的子文件夹：%s" % folder)
        if top_images:
            _safe_print(
                "⚠️  父文件夹自身还有 %d 张图片，批量模式只转换子文件夹，它们会被忽略"
                % len(top_images)
            )
        for sub in subs:
            jobs.append((sub, out_dir / ("%s.pdf" % _safe_stem(sub.name))))
    else:
        if not top_images:
            raise ValueError("文件夹内没有图片：%s" % folder)
        jobs.append((folder, out_dir / ("%s.pdf" % _safe_stem(folder.name))))

    if not overwrite:
        jobs = [(src, _unique_path(dst)) for src, dst in jobs]

    if dry_run:
        _safe_print("（--dry-run：只预览，不写文件）")
        for src, dst in jobs:
            n = len(collect_images(src))
            _safe_print("  %s  →  %s  [%d 张图]" % (src.name, dst, n))
        return [], []

    if len(jobs) == 1:
        src, dst = jobs[0]
        try:
            return [(src, dst, convert_one(src, dst, page=page))], []
        except Exception as e:
            return [], [(src, "%s: %s" % (type(e).__name__, e))]

    # ---- 批量：线程池 + 进度网格 ----
    out_dir.mkdir(parents=True, exist_ok=True)
    grid = ProgressGrid([src.name for src, _ in jobs])
    ok, fail = [], []

    def work(idx, src, dst):
        try:
            return idx, src, dst, convert_one(src, dst, page=page, quiet=True), None
        except Exception as e:
            return idx, src, dst, None, "%s: %s" % (type(e).__name__, e)

    workers = max(1, min(MAX_WORKERS, len(jobs)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, i, src, dst) for i, (src, dst) in enumerate(jobs)]
        for fut in as_completed(futures):
            idx, src, dst, result, err = fut.result()
            if err:
                grid.set(idx, TaskStatus.FAIL, err)
                fail.append((src, err))
            else:
                grid.set(idx, TaskStatus.OK)
                ok.append((src, dst, result))

    grid.summary()
    return ok, fail


# ============================ 交互入口 ============================

def prompt_folder():
    """交互式询问文件夹；输入 exit/quit/q 或 EOF 时返回 None。"""
    try:
        raw = input("\n请输入图片文件夹路径（拖入窗口或粘贴，直接回车退出）：").strip()
    except EOFError:
        return None
    if not raw or raw.lower() in ("exit", "quit", "q"):
        return None
    return raw.strip().strip("'\"").strip()


def _check_pillow():
    """检查 Pillow 是否可用，返回 (可用, 版本)。"""
    try:
        import PIL
        return True, getattr(PIL, "__version__", "?")
    except ImportError:
        return False, None


def _print_banner(args):
    _safe_print("=" * 62)
    _safe_print("  图片 → PDF 合并工具（Linux 版）")
    _safe_print("=" * 62)
    has_pil, ver = _check_pillow()
    _safe_print("  JPEG / PNG：直通嵌入，零重编码")
    if has_pil:
        _safe_print("  其他格式：Pillow %s 转码（WebP/BMP/TIFF/GIF/AVIF…）" % ver)
    else:
        _safe_print("  其他格式：未安装 Pillow，仅支持 JPEG/PNG")
    _safe_print("  页面尺寸：%s" % {
        "dpi": "按图片 DPI", "a4": "A4 等比居中", "raw": "1 像素 = 1 pt",
    }.get(args.page, args.page))
    _safe_print("  输出目录：%s" % (Path(args.output_dir).expanduser() if args.output_dir else OUTPUT_DIR))
    _safe_print("=" * 62)


def build_parser():
    p = argparse.ArgumentParser(
        prog="folder_to_pdf_linux",
        description="把文件夹里的图片按自然排序合并成多页 PDF（零重编码直通）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  %(prog)s                         交互模式
  %(prog)s ~/漫画/第01卷            转换单个文件夹
  %(prog)s ~/漫画 --batch           每个子文件夹各生成一个 PDF
  %(prog)s ~/图 -o ~/out/a.pdf      指定输出文件
  %(prog)s ~/图 --page a4           每页 A4 等比居中
  %(prog)s ~/图 --dry-run           只列出会转换哪些文件
""",
    )
    p.add_argument("folder", nargs="?", help="图片文件夹（省略则进入交互模式）")
    p.add_argument("-o", "--output", help="输出 PDF 路径（仅单文件夹时有效）")
    p.add_argument("-d", "--output-dir", help="输出目录（默认 %s）" % OUTPUT_DIR)
    p.add_argument("--batch", action="store_true", help="强制批量：每个子文件夹一个 PDF")
    p.add_argument("--page", default=PAGE_MODE, choices=list(pdf_writer.PAGE_MODES),
                   help="页面尺寸模式（默认 dpi）")
    p.add_argument("--overwrite", action="store_true", help="已存在同名 PDF 时直接覆盖")
    p.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    p.add_argument("-j", "--jobs", type=int, default=MAX_WORKERS,
                   help="批量并发数（默认 %d）" % MAX_WORKERS)
    return p


def main(argv=None):
    _setup_console()
    args = build_parser().parse_args(argv)

    global MAX_WORKERS
    if args.jobs and args.jobs > 0:
        MAX_WORKERS = args.jobs

    _print_banner(args)

    # 单文件夹 + -o：输出文件由用户指定
    if args.output and args.folder:
        out_path = Path(args.output).expanduser()
        if not args.overwrite:
            out_path = _unique_path(out_path)
        folder = Path(args.folder).expanduser().resolve()
        try:
            res = convert_one(folder, out_path, page=args.page)
            _safe_print("\n完成：%s" % res["output"])
            return 0
        except Exception as e:
            _safe_print("\n❌ 出错：%s: %s" % (type(e).__name__, e))
            return 1

    # 非交互：直接给了文件夹
    if args.folder:
        try:
            ok, fail = convert_folder(
                args.folder, output_dir=args.output_dir, page=args.page,
                batch=args.batch, overwrite=args.overwrite, dry_run=args.dry_run,
            )
        except Exception as e:
            _safe_print("\n❌ 出错：%s: %s" % (type(e).__name__, e))
            return 1
        _safe_print("\n完成：成功 %d，失败 %d" % (len(ok), len(fail)))
        return 0 if not fail else 1

    # 交互循环（转换完不退出，可继续拖入下一个文件夹）
    while True:
        raw = prompt_folder()
        if raw is None:
            _safe_print("再见。")
            return 0
        try:
            convert_folder(
                raw, output_dir=args.output_dir, page=args.page,
                batch=args.batch, overwrite=args.overwrite, dry_run=args.dry_run,
            )
        except (NotADirectoryError, ValueError) as e:
            _safe_print("⚠️  %s" % e)
        except KeyboardInterrupt:
            _safe_print("\n已中断。")
            return 130
        except Exception as e:
            _safe_print("❌ 出错：%s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        _safe_print("\n已中断。")
        sys.exit(130)
    except BrokenPipeError:
        sys.exit(0)
