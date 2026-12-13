#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""folder_to_pdf_linux.py + pdf_writer.py 的单元测试（unittest，无需 IrfanView）。

跑法：
    python3 -m unittest test_linux -v

与 Windows 版测试一样，用 importlib 从相对路径加载模块，因此
在任意目录、任意平台（Linux/macOS/Windows）都能跑。
"""

import importlib.util
import io
import os
import shutil
import struct
import sys
import tempfile
import unittest
import unittest.mock
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


pdf_writer = _load("pdf_writer", "pdf_writer.py")
app = _load("folder_to_pdf_linux", "folder_to_pdf_linux.py")


# ---------------------------------------------------------------- 工具

def _png_bytes(width, height, color_type, bit_depth=8, palette=None,
               trns=None, interlace=0, idat=None):
    """手工拼一个最小 PNG，用于不依赖 Pillow 的解析测试。"""
    def chunk(ctype, body):
        return (struct.pack(">I", len(body)) + ctype + body
                + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, interlace)
    out = pdf_writer.PNG_SIG + chunk(b"IHDR", ihdr)
    if palette:
        out += chunk(b"PLTE", palette)
    if trns:
        out += chunk(b"tRNS", trns)
    out += chunk(b"IDAT", idat if idat is not None else zlib.compress(b"\x00" * 32))
    out += chunk(b"IEND", b"")
    return out


def _real_png(width=8, height=8, mode="RGB"):
    """用 Pillow 造真 PNG；没有 Pillow 就跳过调用方。"""
    from PIL import Image
    im = Image.new(mode, (width, height))
    if mode == "RGB":
        im.putdata([(x * 7 % 256, y * 11 % 256, 90) for y in range(height) for x in range(width)])
    elif mode == "L":
        im.putdata([(x * 13 + y * 5) % 256 for y in range(height) for x in range(width)])
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _real_jpeg(width=16, height=12, quality=88):
    from PIL import Image
    im = Image.new("RGB", (width, height))
    im.putdata([(x * 9 % 256, y * 17 % 256, 40) for y in range(height) for x in range(width)])
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _have_pillow():
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="i2p_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, data):
        p = self.tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


# ---------------------------------------------------------------- 自然排序

class TestNaturalKey(unittest.TestCase):
    def test_numeric_order(self):
        names = ["10.jpg", "2.jpg", "1.jpg", "20.jpg"]
        self.assertEqual(sorted(names, key=app.natural_key),
                         ["1.jpg", "2.jpg", "10.jpg", "20.jpg"])

    def test_case_insensitive(self):
        names = ["B.jpg", "a.jpg", "C.jpg"]
        self.assertEqual(sorted(names, key=app.natural_key), ["a.jpg", "B.jpg", "C.jpg"])

    def test_zero_padded(self):
        names = ["p009.jpg", "p10.jpg", "p001.jpg"]
        self.assertEqual(sorted(names, key=app.natural_key),
                         ["p001.jpg", "p009.jpg", "p10.jpg"])

    def test_chinese_names(self):
        names = ["第10页.jpg", "第2页.jpg", "第1页.jpg"]
        self.assertEqual(sorted(names, key=app.natural_key),
                         ["第1页.jpg", "第2页.jpg", "第10页.jpg"])


# ---------------------------------------------------------------- 收集图片

class TestCollect(TempDirCase):
    def test_top_level_only(self):
        self.write("a.jpg", b"x")
        self.write("b.png", b"x")
        self.write("sub/c.jpg", b"x")
        found = app.collect_images(self.tmp)
        self.assertEqual([p.name for p in found], ["a.jpg", "b.png"])

    def test_extension_filter_case_insensitive(self):
        self.write("a.JPG", b"x")
        self.write("b.PnG", b"x")
        self.write("c.txt", b"x")
        self.assertEqual([p.name for p in app.collect_images(self.tmp)], ["a.JPG", "b.PnG"])

    def test_natural_sort_applied(self):
        for n in ("10.jpg", "2.jpg", "1.jpg"):
            self.write(n, b"x")
        self.assertEqual([p.name for p in app.collect_images(self.tmp)],
                         ["1.jpg", "2.jpg", "10.jpg"])

    def test_hidden_files_skipped(self):
        self.write(".hidden.jpg", b"x")
        self.write("real.jpg", b"x")
        self.assertEqual([p.name for p in app.collect_images(self.tmp)], ["real.jpg"])

    def test_missing_folder_returns_empty(self):
        self.assertEqual(app.collect_images(self.tmp / "nope"), [])

    def test_subfolders_with_images(self):
        self.write("sub1/a.jpg", b"x")
        self.write("sub2/b.jpg", b"x")
        self.write("sub3/readme.txt", b"x")
        self.write("top.jpg", b"x")
        subs = app.subfolders_with_images(self.tmp)
        self.assertEqual([p.name for p in subs], ["sub1", "sub2"])

    def test_subfolders_empty_when_none(self):
        self.write("a.jpg", b"x")
        self.assertEqual(app.subfolders_with_images(self.tmp), [])


# ---------------------------------------------------------------- 文件名

class TestNaming(unittest.TestCase):
    def test_safe_stem_keeps_chinese(self):
        self.assertEqual(app._safe_stem("第01卷"), "第01卷")

    def test_safe_stem_strips_path_separators(self):
        self.assertEqual(app._safe_stem("a/b:c*d"), "a_b_c_d")

    def test_safe_stem_fallback(self):
        self.assertEqual(app._safe_stem("   "), "output")
        self.assertEqual(app._safe_stem(""), "output")

    def test_unique_path_appends_counter(self):
        tmp = Path(tempfile.mkdtemp(prefix="i2p_name_"))
        try:
            target = tmp / "x.pdf"
            target.write_bytes(b"")
            self.assertEqual(app._unique_path(target).name, "x (2).pdf")
            (tmp / "x (2).pdf").write_bytes(b"")
            self.assertEqual(app._unique_path(target).name, "x (3).pdf")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_unique_path_passthrough(self):
        tmp = Path(tempfile.mkdtemp(prefix="i2p_name_"))
        try:
            target = tmp / "fresh.pdf"
            self.assertEqual(app._unique_path(target), target)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- human_size

class TestHumanSize(unittest.TestCase):
    def test_bytes(self):
        self.assertEqual(app.human_size(0), "0 B")
        self.assertEqual(app.human_size(999), "999 B")

    def test_kb_mb(self):
        self.assertEqual(app.human_size(1000), "1.0 KB")
        self.assertEqual(app.human_size(2_500_000), "2.5 MB")


# ---------------------------------------------------------------- PNG 解析

class TestPngParsing(unittest.TestCase):
    def test_rejects_non_png(self):
        with self.assertRaises(ValueError):
            pdf_writer.png_chunks(b"not a png")

    def test_parses_ihdr(self):
        info = pdf_writer.png_chunks(_png_bytes(7, 9, 2))
        self.assertEqual((info["width"], info["height"]), (7, 9))
        self.assertEqual(info["color_type"], 2)

    def test_missing_idat_raises(self):
        data = _png_bytes(4, 4, 2, idat=b"")
        # 手工拼一个没有 IDAT 的 PNG
        def chunk(ctype, body):
            return (struct.pack(">I", len(body)) + ctype + body
                    + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF))
        data = (pdf_writer.PNG_SIG
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
                + chunk(b"IEND", b""))
        with self.assertRaises(ValueError):
            pdf_writer.png_chunks(data)

    def test_palette_passthrough_allowed_at_8bit(self):
        palette = bytes(range(48))  # 16 色
        info = pdf_writer.png_chunks(_png_bytes(5, 5, 3, palette=palette))
        self.assertTrue(pdf_writer.png_can_passthrough(info))

    def test_palette_rejected_below_8bit(self):
        palette = bytes(range(48))
        for depth in (1, 2, 4):
            info = pdf_writer.png_chunks(_png_bytes(5, 5, 3, bit_depth=depth, palette=palette))
            self.assertFalse(pdf_writer.png_can_passthrough(info), "bit_depth=%d 不该直通" % depth)

    def test_interlaced_rejected(self):
        info = pdf_writer.png_chunks(_png_bytes(5, 5, 2, interlace=1))
        self.assertFalse(pdf_writer.png_can_passthrough(info))

    def test_rgba_passthrough(self):
        info = pdf_writer.png_chunks(_png_bytes(5, 5, 6))
        self.assertTrue(pdf_writer.png_can_passthrough(info))

    def test_16bit_rejected(self):
        info = pdf_writer.png_chunks(_png_bytes(5, 5, 2, bit_depth=16))
        self.assertFalse(pdf_writer.png_can_passthrough(info))

    def test_phys_gives_dpi(self):
        def chunk(ctype, body):
            return (struct.pack(">I", len(body)) + ctype + body
                    + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF))
        data = (pdf_writer.PNG_SIG
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
                # 11811 像素/米 = 300 DPI
                + chunk(b"pHYs", struct.pack(">IIB", 11811, 11811, 1))
                + chunk(b"IDAT", zlib.compress(b"\x00" * 64))
                + chunk(b"IEND", b""))
        info = pdf_writer.png_chunks(data)
        self.assertAlmostEqual(info["dpi"][0], 299.9994, places=3)
        self.assertAlmostEqual(info["dpi"][1], 299.9994, places=3)


# ---------------------------------------------------------------- PNG 反过滤

class TestPngUnfilter(unittest.TestCase):
    def test_filter_none(self):
        raw = b"\x00" + bytes([1, 2, 3])
        self.assertEqual(pdf_writer.png_unfilter(raw, 3, 1, 1), bytes([1, 2, 3]))

    def test_filter_sub(self):
        # filter 1: 每字节加左侧像素
        raw = b"\x01" + bytes([10, 10, 10])
        self.assertEqual(pdf_writer.png_unfilter(raw, 3, 1, 1), bytes([10, 20, 30]))

    def test_filter_up(self):
        row0 = b"\x00" + bytes([5, 5, 5])
        row1 = b"\x02" + bytes([1, 1, 1])
        out = pdf_writer.png_unfilter(row0 + row1, 3, 2, 1)
        self.assertEqual(out, bytes([5, 5, 5, 6, 6, 6]))

    def test_filter_average(self):
        raw = b"\x03" + bytes([10, 10])
        # x=0: left=0, up=0 → 10 + 0 = 10
        # x=1: left=10, up=0 → 10 + 5 = 15
        self.assertEqual(pdf_writer.png_unfilter(raw, 2, 1, 1), bytes([10, 15]))

    def test_filter_paeth(self):
        # x=0: a=0,b=0,c=0 → p=0 → 选 a=0 → 10
        # x=1: a=10,b=0,c=0 → p=10, pa=0,pb=10,pc=10 → 选 a=10 → 20
        raw = b"\x04" + bytes([10, 10])
        self.assertEqual(pdf_writer.png_unfilter(raw, 2, 1, 1), bytes([10, 20]))

    def test_unknown_filter_raises(self):
        with self.assertRaises(ValueError):
            pdf_writer.png_unfilter(b"\x09" + bytes([1, 2]), 2, 1, 1)

    def test_truncated_raises(self):
        with self.assertRaises(ValueError):
            pdf_writer.png_unfilter(b"\x00\x01", 5, 1, 1)


class TestSplitAlpha(TempDirCase):
    """alpha 拆分的两条路径必须产出完全一致的字节。"""

    def _rgba_png(self, w=17, h=13):
        from PIL import Image
        import random
        rnd = random.Random(42)
        im = Image.new("RGBA", (w, h))
        im.putdata([(rnd.randrange(256), rnd.randrange(256),
                     rnd.randrange(256), rnd.randrange(256))
                    for _ in range(w * h)])
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_fast_path_matches_pure(self):
        path = self.write("a.png", self._rgba_png())
        info = pdf_writer.png_chunks(path.read_bytes())
        fast = pdf_writer.png_split_alpha(info, path)
        orig = pdf_writer._split_alpha_pillow
        pdf_writer._split_alpha_pillow = lambda *a, **k: None
        try:
            pure = pdf_writer.png_split_alpha(info, path)
        finally:
            pdf_writer._split_alpha_pillow = orig
        self.assertEqual(fast, pure)
        self.assertEqual(zlib.decompress(fast[0]), zlib.decompress(pure[0]))
        self.assertEqual(zlib.decompress(fast[1]), zlib.decompress(pure[1]))

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_pure_path_content_correct(self):
        from PIL import Image
        path = self.write("a.png", self._rgba_png(9, 7))
        info = pdf_writer.png_chunks(path.read_bytes())
        orig = pdf_writer._split_alpha_pillow
        pdf_writer._split_alpha_pillow = lambda *a, **k: None
        try:
            base_z, alpha_z = pdf_writer.png_split_alpha(info, path)
        finally:
            pdf_writer._split_alpha_pillow = orig
        with Image.open(path) as im:
            px = im.convert("RGBA").tobytes()
        expect_base = bytearray(9 * 7 * 3)
        expect_base[0::3] = px[0::4]
        expect_base[1::3] = px[1::4]
        expect_base[2::3] = px[2::4]
        self.assertEqual(zlib.decompress(base_z), bytes(expect_base))
        self.assertEqual(zlib.decompress(alpha_z), bytes(px[3::4]))

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_gray_alpha_split(self):
        from PIL import Image
        im = Image.new("LA", (6, 5))
        im.putdata([(i * 7 % 256, i * 11 % 256) for i in range(30)])
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        path = self.write("g.png", buf.getvalue())
        info = pdf_writer.png_chunks(path.read_bytes())
        base_z, alpha_z = pdf_writer.png_split_alpha(info, path)
        px = im.tobytes()
        self.assertEqual(zlib.decompress(base_z), bytes(px[0::2]))
        self.assertEqual(zlib.decompress(alpha_z), bytes(px[1::2]))

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_path_none_still_works(self):
        path = self.write("a.png", self._rgba_png())
        info = pdf_writer.png_chunks(path.read_bytes())
        base_z, alpha_z = pdf_writer.png_split_alpha(info)
        self.assertEqual(len(zlib.decompress(base_z)), 17 * 13 * 3)
        self.assertEqual(len(zlib.decompress(alpha_z)), 17 * 13)


# ---------------------------------------------------------------- JPEG 解析

class TestJpegParsing(unittest.TestCase):
    def test_rejects_non_jpeg(self):
        with self.assertRaises(ValueError):
            pdf_writer.jpeg_info(b"\x00\x01\x02")

    def test_missing_sof_raises(self):
        with self.assertRaises(ValueError):
            pdf_writer.jpeg_info(b"\xff\xd8\xff\xd9")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_reads_dimensions(self):
        info = pdf_writer.jpeg_info(_real_jpeg(40, 30))
        self.assertEqual((info["width"], info["height"]), (40, 30))
        self.assertEqual(info["components"], 3)
        self.assertEqual(info["orientation"], 1)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_progressive_detected(self):
        from PIL import Image
        im = Image.new("RGB", (20, 20), (10, 20, 30))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", progressive=True)
        info = pdf_writer.jpeg_info(buf.getvalue())
        self.assertTrue(info["progressive"])

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_grayscale_components(self):
        from PIL import Image
        im = Image.new("L", (20, 20), 128)
        buf = io.BytesIO()
        im.save(buf, format="JPEG")
        info = pdf_writer.jpeg_info(buf.getvalue())
        self.assertEqual(info["components"], 1)
        self.assertEqual(pdf_writer._jpeg_colorspace(1)[0], "/DeviceGray")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_exif_orientation(self):
        from PIL import Image
        im = Image.new("RGB", (20, 20), (1, 2, 3))
        exif = Image.Exif()
        exif[0x0112] = 6
        buf = io.BytesIO()
        im.save(buf, format="JPEG", exif=exif)
        self.assertEqual(pdf_writer.jpeg_info(buf.getvalue())["orientation"], 6)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_exif_dpi(self):
        from PIL import Image
        im = Image.new("RGB", (20, 20), (1, 2, 3))
        exif = Image.Exif()
        exif[0x011A] = 300.0
        exif[0x011B] = 300.0
        exif[0x0128] = 2
        buf = io.BytesIO()
        im.save(buf, format="JPEG", exif=exif)
        info = pdf_writer.jpeg_info(buf.getvalue())
        self.assertAlmostEqual(info["dpi"][0], 300.0, places=1)

    def test_cmyk_not_passthrough(self):
        self.assertEqual(pdf_writer._jpeg_colorspace(4), (None, 0))


# ---------------------------------------------------------------- 几何

class TestGeometry(unittest.TestCase):
    def test_dpi_mode(self):
        pw, ph, dw, dh, x, y = pdf_writer._geometry(300, 600, (300, 300), "dpi")
        self.assertAlmostEqual(pw, 72.0)
        self.assertAlmostEqual(ph, 144.0)
        self.assertEqual((dw, dh, x, y), (pw, ph, 0.0, 0.0))

    def test_a4_fits_and_centers(self):
        pw, ph, dw, dh, x, y = pdf_writer._geometry(100, 100, (96, 96), "a4")
        self.assertAlmostEqual(pw, pdf_writer.A4_POINTS[0])
        self.assertAlmostEqual(ph, pdf_writer.A4_POINTS[1])
        self.assertAlmostEqual(dw, dh)
        # 正方形图放进 A4：宽度撑满，水平居中偏移 0，垂直居中偏移 = 剩余高度一半
        self.assertAlmostEqual(x, 0.0)
        self.assertAlmostEqual(y, (ph - dh) / 2)
        self.assertLessEqual(dw, pw + 1e-9)
        self.assertLessEqual(dh, ph + 1e-9)

    def test_raw_mode(self):
        pw, ph, dw, dh, x, y = pdf_writer._geometry(123, 456, (96, 96), "raw")
        self.assertEqual((pw, ph, dw, dh, x, y), (123.0, 456.0, 123.0, 456.0, 0.0, 0.0))

    def test_invalid_page_mode(self):
        with self.assertRaises(ValueError):
            pdf_writer._geometry(10, 10, (96, 96), "letter")

    def test_num_formatting(self):
        self.assertEqual(pdf_writer._num(0.0), "0")
        self.assertEqual(pdf_writer._num(595.27559055), "595.2756")
        self.assertEqual(pdf_writer._num(72), "72")
        # 不能出现科学计数法
        self.assertNotIn("e", pdf_writer._num(1e-7).lower())


# ---------------------------------------------------------------- PDF 结构

class TestPdfStructure(TempDirCase):
    def _build(self, names, **kw):
        out = self.tmp / "out.pdf"
        pdf_writer.build_pdf(names, out, **kw)
        return out

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_single_jpeg_passthrough(self):
        src = self.write("a.jpg", _real_jpeg(20, 15))
        out = self._build([src])
        data = out.read_bytes()
        self.assertTrue(data.startswith(b"%PDF-1.4"))
        self.assertIn(b"/DCTDecode", data)
        self.assertIn(b"/Count 1", data)
        self.assertTrue(data.rstrip().endswith(b"%%EOF"))

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_multi_page_count(self):
        srcs = [self.write("p%d.jpg" % i, _real_jpeg(10, 10)) for i in range(5)]
        out = self._build(srcs)
        self.assertIn(b"/Count 5", out.read_bytes())

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_png_flate(self):
        src = self.write("a.png", _real_png())
        out = self._build([src])
        data = out.read_bytes()
        self.assertIn(b"/FlateDecode", data)
        self.assertIn(b"/Predictor 15", data)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_rgba_gets_smask(self):
        from PIL import Image
        im = Image.new("RGBA", (8, 8), (1, 2, 3, 128))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        src = self.write("a.png", buf.getvalue())
        out = self._build([src])
        self.assertIn(b"/SMask", out.read_bytes())

    def test_empty_list_raises(self):
        with self.assertRaises(ValueError):
            pdf_writer.build_pdf([], self.tmp / "x.pdf")

    def test_bad_page_mode_raises(self):
        with self.assertRaises(ValueError):
            pdf_writer.build_pdf([self.tmp / "a.jpg"], self.tmp / "x.pdf", page="letter")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_stale_pdf_removed_before_conversion(self):
        out = self.tmp / "out.pdf"
        out.write_bytes(b"STALE")
        src = self.write("a.jpg", _real_jpeg())
        pdf_writer.build_pdf([src], out)
        self.assertNotEqual(out.read_bytes(), b"STALE")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_failure_leaves_no_partial_pdf(self):
        good = self.write("a.jpg", _real_jpeg())
        bad = self.write("b.jpg", b"not a jpeg at all")
        out = self.tmp / "out.pdf"
        with self.assertRaises(pdf_writer.PageError):
            pdf_writer.build_pdf([good, bad], out)
        self.assertFalse(out.exists(), "失败后不应留下 PDF")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_no_temp_residue(self):
        src = self.write("a.jpg", _real_jpeg())
        pdf_writer.build_pdf([src], self.tmp / "out.pdf")
        leftovers = [p.name for p in self.tmp.iterdir() if p.name.startswith(".i2p_")]
        self.assertEqual(leftovers, [])

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_cancel_raises_and_cleans(self):
        src = self.write("a.jpg", _real_jpeg())
        out = self.tmp / "out.pdf"
        with self.assertRaises(pdf_writer.ConversionCancelled):
            pdf_writer.build_pdf([src, src], out, should_cancel=lambda: True)
        self.assertFalse(out.exists())

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_output_mode_follows_umask(self):
        src = self.write("a.jpg", _real_jpeg())
        out = self._build([src])
        mode = out.stat().st_mode & 0o777
        self.assertNotEqual(mode, 0o600, "不该被 mkstemp 的 0600 权限固定")
        self.assertTrue(mode & 0o400, "至少属主可读")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_progress_called_per_page(self):
        srcs = [self.write("p%d.jpg" % i, _real_jpeg()) for i in range(3)]
        seen = []
        pdf_writer.build_pdf(srcs, self.tmp / "out.pdf",
                             progress=lambda d, t, n: seen.append((d, t, n)))
        self.assertEqual([s[0] for s in seen], [1, 2, 3])
        self.assertEqual(seen[-1][1], 3)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_title_utf16(self):
        src = self.write("a.jpg", _real_jpeg())
        out = self._build([src], title="漫画 第01卷")
        data = out.read_bytes()
        self.assertIn("漫画 第01卷".encode("utf-16-be").hex().encode(), data)


# ---------------------------------------------------------------- 转换调度

class TestConvertFolder(TempDirCase):
    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_single_folder(self):
        self.write("a.jpg", _real_jpeg())
        ok, fail = app.convert_folder(self.tmp, output_dir=self.tmp / "out")
        self.assertEqual(len(ok), 1)
        self.assertEqual(fail, [])
        self.assertTrue((self.tmp / "out" / (self.tmp.name + ".pdf")).exists())

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_batch_mode(self):
        self.write("s1/a.jpg", _real_jpeg())
        self.write("s2/b.jpg", _real_jpeg())
        ok, fail = app.convert_folder(self.tmp, output_dir=self.tmp / "out")
        self.assertEqual(len(ok), 2)
        self.assertEqual(fail, [])
        self.assertEqual(sorted(p.name for p in (self.tmp / "out").glob("*.pdf")),
                         ["s1.pdf", "s2.pdf"])

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_forced_batch_on_flat_folder_raises(self):
        self.write("a.jpg", _real_jpeg())
        with self.assertRaises(ValueError):
            app.convert_folder(self.tmp, output_dir=self.tmp / "out", batch=True)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_batch_ignores_parent_images_with_warning(self):
        self.write("top.jpg", _real_jpeg())
        self.write("s1/a.jpg", _real_jpeg())
        ok, fail = app.convert_folder(self.tmp, output_dir=self.tmp / "out")
        self.assertEqual(len(ok), 1)
        self.assertEqual([p[0].name for p in ok], ["s1"])

    def test_not_a_directory_raises(self):
        with self.assertRaises(NotADirectoryError):
            app.convert_folder(self.tmp / "nope", output_dir=self.tmp / "out")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_empty_folder_raises(self):
        with self.assertRaises(ValueError):
            app.convert_folder(self.tmp, output_dir=self.tmp / "out")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_batch_failure_is_reported_not_raised(self):
        self.write("good/a.jpg", _real_jpeg())
        self.write("bad/b.jpg", b"corrupt")
        ok, fail = app.convert_folder(self.tmp, output_dir=self.tmp / "out")
        self.assertEqual(len(ok), 1)
        self.assertEqual(len(fail), 1)
        self.assertEqual(fail[0][0].name, "bad")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_no_overwrite_by_default(self):
        self.write("a.jpg", _real_jpeg())
        out_dir = self.tmp / "out"
        app.convert_folder(self.tmp, output_dir=out_dir)
        app.convert_folder(self.tmp, output_dir=out_dir)
        names = sorted(p.name for p in out_dir.glob("*.pdf"))
        self.assertEqual(len(names), 2)
        self.assertIn("%s (2).pdf" % self.tmp.name, names)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_overwrite_flag(self):
        self.write("a.jpg", _real_jpeg())
        out_dir = self.tmp / "out"
        app.convert_folder(self.tmp, output_dir=out_dir)
        app.convert_folder(self.tmp, output_dir=out_dir, overwrite=True)
        self.assertEqual(len(list(out_dir.glob("*.pdf"))), 1)

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_dry_run_writes_nothing(self):
        self.write("s1/a.jpg", _real_jpeg())
        ok, fail = app.convert_folder(self.tmp, output_dir=self.tmp / "out", dry_run=True)
        self.assertEqual((ok, fail), ([], []))
        self.assertFalse((self.tmp / "out").exists())


# ---------------------------------------------------------------- 交互/入口

class TestPromptAndCli(TempDirCase):
    def test_prompt_exit_words(self):
        for word in ("exit", "quit", "q", "EXIT"):
            with unittest.mock.patch("builtins.input", return_value=word):
                self.assertIsNone(app.prompt_folder())

    def test_prompt_eof_returns_none(self):
        with unittest.mock.patch("builtins.input", side_effect=EOFError):
            self.assertIsNone(app.prompt_folder())

    def test_prompt_strips_quotes(self):
        with unittest.mock.patch("builtins.input", return_value="  '/tmp/x'  "):
            self.assertEqual(app.prompt_folder(), "/tmp/x")

    def test_parser_defaults(self):
        args = app.build_parser().parse_args([])
        self.assertIsNone(args.folder)
        self.assertEqual(args.page, app.PAGE_MODE)
        self.assertFalse(args.batch)

    def test_parser_page_choices(self):
        args = app.build_parser().parse_args(["x", "--page", "a4"])
        self.assertEqual(args.page, "a4")

    @unittest.skipUnless(_have_pillow(), "需要 Pillow")
    def test_main_with_folder(self):
        self.write("a.jpg", _real_jpeg())
        rc = app.main([str(self.tmp), "-d", str(self.tmp / "out")])
        self.assertEqual(rc, 0)

    def test_main_missing_folder(self):
        rc = app.main([str(self.tmp / "nope")])
        self.assertEqual(rc, 1)


# ---------------------------------------------------------------- 进度网格

class TestProgressGrid(unittest.TestCase):
    def test_counts(self):
        g = app.ProgressGrid(["a", "b", "c"], stream=io.StringIO())
        g.set(0, app.TaskStatus.OK)
        g.set(1, app.TaskStatus.FAIL, "boom")
        self.assertEqual(g.results.count(app.TaskStatus.OK), 1)
        self.assertEqual(g.results.count(app.TaskStatus.FAIL), 1)
        self.assertEqual(g.results.count(app.TaskStatus.PENDING), 1)

    def test_bar_full(self):
        g = app.ProgressGrid(["a"], stream=io.StringIO())
        self.assertNotIn("░", g._bar(1, 1))
        self.assertNotIn("█", g._bar(0, 1))

    def test_eta_zero_done(self):
        g = app.ProgressGrid(["a"], stream=io.StringIO())
        self.assertEqual(g._eta(0, 1), "--:--")

    def test_errors_collected(self):
        g = app.ProgressGrid(["a"], stream=io.StringIO())
        g.set(0, app.TaskStatus.FAIL, "err")
        self.assertEqual(g.errors[0], "err")


# ---------------------------------------------------------------- 控制台安全

class TestConsoleSafety(unittest.TestCase):
    def test_safe_print_handles_unicode(self):
        buf = io.StringIO()
        with unittest.mock.patch("sys.stdout", buf):
            app._safe_print("✅ 完成")
        self.assertIn("完成", buf.getvalue())

    def test_setup_console_does_not_raise(self):
        app._setup_console()  # 幂等，任何平台都不能抛

    def test_display_width_cjk(self):
        self.assertEqual(app._display_width("ab"), 2)
        self.assertEqual(app._display_width("中文"), 4)



if __name__ == "__main__":
    unittest.main(verbosity=2)
