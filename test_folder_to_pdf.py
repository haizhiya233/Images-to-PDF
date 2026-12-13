#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""folder_to_pdf.py 核心逻辑的单元测试（unittest，无外部依赖）。

运行：python -m unittest test_folder_to_pdf -v
在 WSL/Linux 主机上可运行（不测试需要 winreg/PDF.dll 的探测与插件逻辑）。
"""

import unittest
import tempfile
import os
import sys
import subprocess
import zipfile
from unittest.mock import patch
from pathlib import Path

# 让测试能 import 到目标脚本（Windows 中文路径在 WSL 下也可访问）
SCRIPT_PATH = Path(__file__).parent / "folder_to_pdf.py"
import importlib.util

spec = importlib.util.spec_from_file_location("folder_to_pdf", SCRIPT_PATH)
assert spec is not None and spec.loader is not None, "无法加载 folder_to_pdf.py"
folder_to_pdf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(folder_to_pdf)

launcher_spec = importlib.util.spec_from_file_location("launcher", Path(__file__).parent / "launcher.py")
assert launcher_spec is not None and launcher_spec.loader is not None
launcher = importlib.util.module_from_spec(launcher_spec)
launcher_spec.loader.exec_module(launcher)

natural_key = folder_to_pdf.natural_key
collect_images = folder_to_pdf.collect_images
build_multipdf_cmd = folder_to_pdf.build_multipdf_cmd
subfolders_with_images = folder_to_pdf.subfolders_with_images
set_irfanview_override = folder_to_pdf.set_irfanview_override
IMAGE_EXTS = folder_to_pdf.IMAGE_EXTS
ini_encoding = folder_to_pdf.ini_encoding
apply_pdf_compression = folder_to_pdf.apply_pdf_compression


class TestNaturalKey(unittest.TestCase):
    """自然排序：数字感知，'2' 排 '10' 前；字母顺序且大小写无关。"""

    def test_numeric_order(self):
        names = ["10.jpg", "2.jpg", "1.jpg", "001.jpg"]
        # natural_key 对数值相同的项（1 vs 001）保持输入稳定顺序
        self.assertEqual(
            sorted(names, key=natural_key),
            ["1.jpg", "001.jpg", "2.jpg", "10.jpg"],
        )

    def test_numeric_sort_correct(self):
        # 模拟 000~105 的命名
        names = [f"{i:03d}.jpg" for i in range(105, -1, -1)]
        sorted_names = sorted(names, key=natural_key)
        self.assertEqual(sorted_names[0], "000.jpg")
        self.assertEqual(sorted_names[-1], "105.jpg")
        self.assertEqual(len(sorted_names), 106)

    def test_case_insensitive_alpha(self):
        names = ["B.jpg", "a.jpg", "C.jpg", "b.jpg"]
        self.assertEqual(
            sorted(names, key=natural_key),
            ["a.jpg", "B.jpg", "b.jpg", "C.jpg"],
        )


class TestCollectImages(unittest.TestCase):
    """仅顶层、按扩展名过滤、自然序排序、空文件夹报错。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_collects_only_images_top_level(self):
        (self.folder / "2.png").write_bytes(b"x")
        (self.folder / "1.jpg").write_bytes(b"x")
        (self.folder / "10.txt").write_bytes(b"x")  # 非图片
        (self.folder / "sub").mkdir()
        (self.folder / "sub" / "3.jpg").write_bytes(b"x")  # 子文件夹应被忽略
        imgs = collect_images(self.folder)
        self.assertEqual([p.name for p in imgs], ["1.jpg", "2.png"])

    def test_natural_sort(self):
        (self.folder / "10.jpg").write_bytes(b"x")
        (self.folder / "2.jpg").write_bytes(b"x")
        imgs = collect_images(self.folder)
        self.assertEqual([p.name for p in imgs], ["2.jpg", "10.jpg"])

    def test_empty_folder_raises(self):
        with self.assertRaises(ValueError):
            collect_images(self.folder)

    def test_nonexistent_folder_raises(self):
        with self.assertRaises(ValueError):
            collect_images(Path(self.folder) / "nope")

    def test_extension_match_case_insensitive(self):
        (self.folder / "A.PNG").write_bytes(b"x")
        (self.folder / "b.Jpg").write_bytes(b"x")
        imgs = collect_images(self.folder)
        self.assertEqual(len(imgs), 2)


class TestBuildMultipdfCmd(unittest.TestCase):
    """命令构建：短列表直传 CLI；长列表回退 filelist（ANSI 编码）。

    两个分支都用 limit 参数显式驱动，不依赖本机路径长度——否则测试会在
    不同用户名/安装路径的机器上时红时绿。
    """

    def test_short_direct_list(self):
        out = Path(r"C:\out\out.pdf")
        imgs = [Path(r"C:\img\a.jpg"), Path(r"C:\img\b.jpg")]
        cmd, tmp = build_multipdf_cmd(Path("i_view64.exe"), out, imgs, limit=10 ** 6)
        self.assertIsNone(tmp)
        self.assertIn("/multipdf=", cmd)
        self.assertIn('"C:\\img\\a.jpg"', cmd)
        self.assertIn('"C:\\img\\b.jpg"', cmd)
        self.assertTrue(cmd.endswith("/cmdexit"))

    def test_long_list_falls_back_to_filelist(self):
        # limit=1 强制走回退分支（真实路径长度无关）
        out = Path(r"C:\out\out.pdf")
        imgs = [Path(r"C:\img\image_%d.jpg" % i) for i in range(60)]
        cmd, tmp = build_multipdf_cmd(Path("i_view64.exe"), out, imgs, limit=1)
        self.assertIsNotNone(tmp)
        self.assertIn("filelist=", cmd)
        # 文件列表存在且每个路径一行
        # mbcs 仅 Windows 有效，这里用系统默认编码（与生产代码的兜底一致）
        import sys
        with open(tmp, "r", encoding=sys.getdefaultencoding()) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 60)
        # 清理
        os.unlink(tmp)

    def test_normal_paths_stay_direct_when_short(self):
        # 短路径应走直传（不含 filelist=），且空格路径不崩溃、引号保留
        out = Path(r"C:\out space\out.pdf")
        imgs = [Path(r"C:\img space\a.jpg")]
        cmd, tmp = build_multipdf_cmd(Path(r"C:\Program Files\IrfanView\i_view64.exe"), out, imgs)
        self.assertIsNone(tmp)
        self.assertNotIn("filelist=", cmd)
        self.assertIn("/multipdf=", cmd)
        # 内嵌引号必须原样保留（shell=True 依赖此特性），不能是转义反斜杠
        self.assertNotIn('\\"', cmd)


class TestSubfoldersWithImages(unittest.TestCase):
    """批量模式检测：只返回含图片的子文件夹，按自然序排序。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_returns_only_subdirs_with_images(self):
        (self.folder / "第1集").mkdir()
        (self.folder / "第1集" / "001.jpg").write_bytes(b"x")
        (self.folder / "第2集").mkdir()
        (self.folder / "第2集" / "002.png").write_bytes(b"x")
        (self.folder / "空集").mkdir()  # 无图片，应被忽略
        (self.folder / "只有文本").mkdir()
        (self.folder / "只有文本" / "a.txt").write_bytes(b"x")
        subs = subfolders_with_images(self.folder)
        self.assertEqual([p.name for p in subs], ["第1集", "第2集"])

    def test_natural_sort_and_ignore_non_image_file_in_sub(self):
        (self.folder / "第10集").mkdir()
        (self.folder / "第10集" / "x.jpg").write_bytes(b"x")
        (self.folder / "第2集").mkdir()
        (self.folder / "第2集" / "x.jpg").write_bytes(b"x")
        subs = subfolders_with_images(self.folder)
        # 自然序：第2集 排在 第10集 前
        self.assertEqual([p.name for p in subs], ["第2集", "第10集"])

    def test_returns_empty_when_no_subdir(self):
        (self.folder / "直接图片.jpg").write_bytes(b"x")
        self.assertEqual(subfolders_with_images(self.folder), [])

    def test_returns_empty_when_no_image_anywhere(self):
        (self.folder / "a").mkdir()
        (self.folder / "a" / "x.txt").write_bytes(b"x")
        self.assertEqual(subfolders_with_images(self.folder), [])


class TestIrfanviewOverride(unittest.TestCase):
    """便携版覆盖：set_irfanview_override 让 resolve_irfanview 优先返回指定路径。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake_exe = Path(self.tmp.name) / "i_view64.exe"
        self.fake_exe.write_bytes(b"fake")

    def tearDown(self):
        set_irfanview_override(None)
        self.tmp.cleanup()

    def test_override_returns_fake_exe(self):
        set_irfanview_override(str(self.fake_exe))
        self.assertEqual(folder_to_pdf.resolve_irfanview(), self.fake_exe)

    def test_clear_override_falls_back_to_normal(self):
        set_irfanview_override(str(self.fake_exe))
        set_irfanview_override(None)
        # 清除后再调会走正常探测，应因找不到 IrfanView 抛 RuntimeError（WSL 无 IrfanView）
        with self.assertRaises(RuntimeError):
            folder_to_pdf.resolve_irfanview()

    def test_override_nonexistent_is_ignored(self):
        set_irfanview_override(str(Path(self.tmp.name) / "nope.exe"))
        # 不存在时不应返回，走正常探测抛 RuntimeError
        with self.assertRaises(RuntimeError):
            folder_to_pdf.resolve_irfanview()


class TestConversionResult(unittest.TestCase):
    """转换失败时不能把旧 PDF 误判为成功；异常路径不留临时文件。"""

    def setUp(self):
        # convert_folder 会写 INI，重定向到临时目录，测试不污染仓库。
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_ini_dir = folder_to_pdf.PDF_INI_DIR
        folder_to_pdf.PDF_INI_DIR = Path(self.tmp.name) / ".irfanview_ini"

    def tearDown(self):
        folder_to_pdf.PDF_INI_DIR = self.orig_ini_dir
        self.tmp.cleanup()

    def test_failed_process_does_not_return_existing_pdf(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            folder = Path(tmp_name) / "images"
            folder.mkdir()
            (folder / "1.jpg").write_bytes(b"x")
            output_dir = Path(tmp_name) / "output"
            output_dir.mkdir()
            old_pdf = output_dir / "images.pdf"
            old_pdf.write_bytes(b"old")

            original_output = folder_to_pdf.OUTPUT_DIR
            folder_to_pdf.OUTPUT_DIR = output_dir
            try:
                with patch.object(
                    folder_to_pdf.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="failed"),
                ):
                    self.assertIsNone(
                        folder_to_pdf.convert_single_folder(folder, Path("i_view64.exe"))
                    )
                self.assertFalse(old_pdf.exists())
            finally:
                folder_to_pdf.OUTPUT_DIR = original_output

    def test_subprocess_errors_do_not_leak_temp_files(self):
        """subprocess.run 抛异常（如超时）时，临时列表文件也必须被清掉。"""
        for exc in (
            subprocess.TimeoutExpired(cmd="i_view64.exe", timeout=600),
            OSError("boom"),
        ):
            with tempfile.TemporaryDirectory() as tmp_name:
                folder = Path(tmp_name) / "images"
                folder.mkdir()
                for i in range(3):
                    (folder / ("%d.jpg" % i)).write_bytes(b"x")
                output_dir = Path(tmp_name) / "output"
                output_dir.mkdir()

                original_output = folder_to_pdf.OUTPUT_DIR
                created = []
                real_build = folder_to_pdf.build_multipdf_cmd

                def spy_build(irfan, out_pdf, imgs, **kw):
                    cmd, tmp_list = real_build(irfan, out_pdf, imgs, limit=1)
                    created.append(tmp_list)
                    return cmd, tmp_list

                folder_to_pdf.OUTPUT_DIR = output_dir
                try:
                    with patch.object(folder_to_pdf, "build_multipdf_cmd", spy_build), \
                         patch.object(folder_to_pdf, "resolve_irfanview",
                                      return_value=Path("i_view64.exe")), \
                         patch.object(folder_to_pdf, "check_pdf_plugin", return_value=None), \
                         patch.object(folder_to_pdf.subprocess, "run", side_effect=exc):
                        self.assertIsNone(
                            folder_to_pdf.convert_folder(str(folder))
                        )
                finally:
                    folder_to_pdf.OUTPUT_DIR = original_output

                self.assertTrue(created and created[0])
                self.assertFalse(os.path.exists(created[0]))


class TestLauncherSafety(unittest.TestCase):
    def test_zip_path_prefix_bypass_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            zip_path = root / "bad.zip"
            destination = root / "out"
            destination.mkdir()
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr("../out-evil/file.txt", "bad")
            with self.assertRaises(ValueError):
                launcher._extract_zip(zip_path, destination)

    def test_unknown_version_requires_explicit_opt_out(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            with patch.object(launcher, "cache_dir", return_value=Path(tmp_name)):
                with self.assertRaises(ValueError):
                    launcher.ensure_irfanview(version="999", no_verify=False)

    def test_download_only_keeps_cache(self):
        """--download-only 的语义是"只填充缓存"，缓存不能被 finally 清理掉。"""
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            exe = root / "iview475" / "i_view64.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"fake")

            with patch.object(launcher, "cache_dir", return_value=root), \
                 patch.object(sys, "argv", ["launcher.py", "--download-only"]):
                with self.assertRaises(SystemExit):
                    launcher.main()

            self.assertTrue(exe.exists(), "download-only 后缓存应保留")

    def test_normal_run_cleans_cache(self):
        """对照：普通运行（非 --download-only/--keep-cache）退出时仍要清理缓存。"""
        with tempfile.TemporaryDirectory() as tmp_name:
            root = Path(tmp_name)
            exe = root / "iview475" / "i_view64.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"fake")

            with patch.object(launcher, "cache_dir", return_value=root), \
                 patch.object(launcher, "run_main", return_value=0), \
                 patch.object(sys, "argv", ["launcher.py"]):
                with self.assertRaises(SystemExit):
                    launcher.main()

            self.assertFalse(root.exists(), "普通运行后缓存应被清理")


class TestIniEncoding(unittest.TestCase):
    """ini_encoding() 必须返回 Python 真正认识的编码名。"""

    def test_returns_usable_codec_name(self):
        # Given: 无前置条件
        import codecs
        # When: 调用 ini_encoding()
        enc = ini_encoding()
        # Then: 返回值可被 codecs.lookup 解析（编码不存在时会抛 LookupError 而失败）
        self.assertIsNotNone(codecs.lookup(enc))


class TestPromptFolder(unittest.TestCase):
    """prompt_folder() 必须把 stdin EOF 当作退出，而不是让 main() 无限重试。"""

    def test_eof_returns_none(self):
        with patch("builtins.input", side_effect=EOFError):
            self.assertIsNone(folder_to_pdf.prompt_folder())

    def test_empty_input_returns_none(self):
        with patch("builtins.input", return_value="  "):
            self.assertIsNone(folder_to_pdf.prompt_folder())

    def test_quit_words_return_none(self):
        for word in ("exit", "quit", "q", "Q"):
            with patch("builtins.input", return_value=word):
                self.assertIsNone(folder_to_pdf.prompt_folder(), word)

    def test_quoted_path_is_stripped(self):
        with patch("builtins.input", return_value='"D:\\My Pics"'):
            self.assertEqual(folder_to_pdf.prompt_folder(), "D:\\My Pics")


class TestTopLevelImagesWarning(unittest.TestCase):
    """批量模式下父文件夹顶层的图片会被跳过，必须提示而不是静默丢弃。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.orig_ini_dir = folder_to_pdf.PDF_INI_DIR
        folder_to_pdf.PDF_INI_DIR = self.folder / ".irfanview_ini"

    def tearDown(self):
        folder_to_pdf.PDF_INI_DIR = self.orig_ini_dir
        self.tmp.cleanup()

    def _run(self, make_top_images):
        if make_top_images:
            (self.folder / "top1.jpg").write_bytes(b"x")
        sub = self.folder / "sub"
        sub.mkdir()
        (sub / "a.jpg").write_bytes(b"x")

        out = []
        with patch.object(folder_to_pdf, "resolve_irfanview", return_value=Path("i_view64.exe")), \
             patch.object(folder_to_pdf, "check_pdf_plugin", return_value=None), \
             patch.object(folder_to_pdf, "convert_folder_batch", return_value=None) as batch, \
             patch.object(folder_to_pdf, "_safe_print", side_effect=out.append):
            folder_to_pdf.convert_folder(str(self.folder))
        self.assertTrue(batch.called)
        return "\n".join(out)

    def test_warns_when_top_level_images_exist(self):
        output = self._run(make_top_images=True)
        self.assertIn("顶层还有 1 张图片", output)

    def test_no_warning_when_only_subdirs(self):
        output = self._run(make_top_images=False)
        self.assertNotIn("顶层还有", output)


class TestApplyPdfCompression(unittest.TestCase):
    """apply_pdf_compression() 生成正确的 INI 文件。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini_dir = Path(self.tmp.name) / ".irfanview_ini"
        # 保存并覆盖模块常量
        self.orig_ini_dir = folder_to_pdf.PDF_INI_DIR
        self.orig_compression = folder_to_pdf.PDF_COMPRESSION
        folder_to_pdf.PDF_INI_DIR = self.ini_dir
        folder_to_pdf.PDF_COMPRESSION = 2  # JPEG q95

    def tearDown(self):
        folder_to_pdf.PDF_INI_DIR = self.orig_ini_dir
        folder_to_pdf.PDF_COMPRESSION = self.orig_compression
        self.tmp.cleanup()

    def test_64bit_exe_produces_i_view64_ini(self):
        # Given: i_view64.exe 路径
        irfan = Path("i_view64.exe")
        # When: 调用 apply_pdf_compression()
        ini_path = apply_pdf_compression(irfan)
        # Then: 生成的文件名为 i_view64.ini
        self.assertEqual(ini_path.name, "i_view64.ini")
        self.assertTrue(ini_path.exists())

    def test_32bit_exe_produces_i_view32_ini(self):
        # Given: i_view32.exe 路径
        irfan = Path("i_view32.exe")
        # When: 调用 apply_pdf_compression()
        ini_path = apply_pdf_compression(irfan)
        # Then: 生成的文件名为 i_view32.ini
        self.assertEqual(ini_path.name, "i_view32.ini")
        self.assertTrue(ini_path.exists())

    def test_ini_contains_pdf_section_and_compr_keys(self):
        # Given: i_view64.exe 路径
        irfan = Path("i_view64.exe")
        # When: 调用 apply_pdf_compression()
        ini_path = apply_pdf_compression(irfan)
        # Then: INI 包含 [PDF] 节和三个 Compr* 键，值等于 PDF_COMPRESSION
        content = ini_path.read_text(encoding=ini_encoding())
        self.assertIn("[PDF]", content)
        self.assertIn("ComprColor=2", content)
        self.assertIn("ComprGray=2", content)
        self.assertIn("ComprBW=2", content)

    def test_creates_directory_when_not_exists(self):
        # Given: 目录不存在
        new_dir = Path(self.tmp.name) / "new_ini_dir"
        folder_to_pdf.PDF_INI_DIR = new_dir
        irfan = Path("i_view64.exe")
        # When: 调用 apply_pdf_compression()
        ini_path = apply_pdf_compression(irfan)
        # Then: 目录被创建，文件存在
        self.assertTrue(new_dir.exists())
        self.assertTrue(ini_path.exists())

    def test_atomic_write_via_tmp_then_replace(self):
        # Given: i_view64.exe 路径
        irfan = Path("i_view64.exe")
        # When: 调用 apply_pdf_compression()
        ini_path = apply_pdf_compression(irfan)
        # Then: 无 .tmp 残留文件（原子替换已完成）
        tmp_files = list(self.ini_dir.glob("*.tmp"))
        self.assertEqual(len(tmp_files), 0)

    def test_invalid_compression_level_raises(self):
        """非法档位不能静默写进 INI（插件行为未定义），应尽早报错。"""
        for bad in (0, 6, 99, -1):
            folder_to_pdf.PDF_COMPRESSION = bad
            with self.assertRaises(ValueError):
                apply_pdf_compression(Path("i_view64.exe"))
            # 报错时不应写出 INI 文件
            self.assertFalse((self.ini_dir / "i_view64.ini").exists())


class TestSingleFolderFailureReason(unittest.TestCase):
    """批量模式失败时要把原因打出来，否则只有一个 ❌ 方格无法排查。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "images"
        self.folder.mkdir()
        (self.folder / "1.jpg").write_bytes(b"x")
        self.orig_output = folder_to_pdf.OUTPUT_DIR
        folder_to_pdf.OUTPUT_DIR = Path(self.tmp.name) / "out"

    def tearDown(self):
        folder_to_pdf.OUTPUT_DIR = self.orig_output
        self.tmp.cleanup()

    def test_reports_nonzero_returncode_with_stderr(self):
        out = []
        with patch.object(folder_to_pdf.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 3, stdout="", stderr="插件缺失")), \
             patch.object(folder_to_pdf, "_safe_print", side_effect=out.append):
            self.assertIsNone(folder_to_pdf.convert_single_folder(self.folder, Path("i_view64.exe")))
        joined = "\n".join(out)
        self.assertIn("返回码 3", joined)
        self.assertIn("插件缺失", joined)

    def test_reports_exception_message(self):
        out = []
        with patch.object(folder_to_pdf.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired(cmd="x", timeout=600)), \
             patch.object(folder_to_pdf, "_safe_print", side_effect=out.append):
            self.assertIsNone(folder_to_pdf.convert_single_folder(self.folder, Path("i_view64.exe")))
        self.assertIn("timed out", "\n".join(out))


class TestBuildMultipdfCmdWithIni(unittest.TestCase):
    """build_multipdf_cmd() 在短路径和长路径两条分支都包含 /ini=。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ini_dir = Path(self.tmp.name) / ".irfanview_ini"
        self.orig_ini_dir = folder_to_pdf.PDF_INI_DIR
        folder_to_pdf.PDF_INI_DIR = self.ini_dir

    def tearDown(self):
        folder_to_pdf.PDF_INI_DIR = self.orig_ini_dir
        self.tmp.cleanup()

    def test_short_direct_list_contains_ini(self):
        # Given: 强制直传分支
        out = Path(r"C:\out\out.pdf")
        imgs = [Path(r"C:\img\a.jpg"), Path(r"C:\img\b.jpg")]
        # When: 调用 build_multipdf_cmd()
        cmd, tmp = build_multipdf_cmd(Path("i_view64.exe"), out, imgs, limit=10 ** 6)
        # Then: 命令包含 /ini=，且无 filelist 回退
        self.assertIsNone(tmp)
        self.assertIn("/ini=", cmd)
        self.assertIn(str(self.ini_dir), cmd)
        self.assertNotIn("filelist=", cmd)
        self.assertTrue(cmd.endswith("/cmdexit"))

    def test_long_list_fallback_contains_ini_and_filelist(self):
        # Given: 强制回退分支
        out = Path(r"C:\out\out.pdf")
        imgs = [Path(r"C:\img\image_%d.jpg" % i) for i in range(60)]
        # When: 调用 build_multipdf_cmd()
        cmd, tmp = build_multipdf_cmd(Path("i_view64.exe"), out, imgs, limit=1)
        # Then: 命令同时包含 /ini= 和 filelist=
        self.assertIsNotNone(tmp)
        self.assertIn("/ini=", cmd)
        self.assertIn(str(self.ini_dir), cmd)
        self.assertIn("filelist=", cmd)
        self.assertTrue(cmd.endswith("/cmdexit"))
        # 清理临时文件
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


if __name__ == "__main__":
    unittest.main()
