#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯标准库 PDF 写入器：把图片按顺序逐页塞进一个最小 PDF 容器。

为什么不用 IrfanView（Windows 版的做法）：
  Linux 上没有 IrfanView，而它的 PDF 插件默认用 Flate 无损重编码——
  把 JPEG 解码成裸 RGB 再压一遍，漫画/截图素材体积膨胀 4~17 倍。
  这里直接自己拼 PDF 容器，按格式走最短路径：

  - JPEG（baseline / progressive / 灰度 / RGB）→ /DCTDecode 字节直通，
    零重编码、像素完全一致，体积 = 源图之和 + 每页几百字节
  - PNG（8 位、非隔行：灰度 / RGB / 调色板）→ /FlateDecode + /Predictor 15，
    IDAT 原样嵌入，同样零重编码（已用 pdfimages 逐像素验证 max diff = 0）
  - PNG 带 alpha（灰度+A / RGBA）→ 解出 alpha 通道，base 走 Flate 直通、
    alpha 作 /SMask，无损且保留透明
  - 其余（16 位或隔行 PNG、WebP、BMP、TIFF、GIF、AVIF、HEIC、CMYK JPEG、
    带 EXIF 旋转的照片）→ 用 Pillow 转成 8 位 PNG 再直通（可选依赖）

  - 逐页流式写盘，内存里始终只有一页
  - 原子落盘（同目录临时文件 + os.replace），失败绝不留半截 PDF
  - 页面尺寸按图片自带 DPI 换算（缺失时按 96 DPI），也可 A4 等比居中

硬依赖：Python 3 标准库。可选：Pillow —— 只有上面那类边缘格式需要它，
JPEG/PNG（占实际素材的绝大多数）不需要任何第三方库。
"""

from pathlib import Path
import io
import os
import shutil
import struct
import tempfile
import zlib

# 可以直接按 /DCTDecode 直通的 JPEG 扩展名
JPEG_EXTS = {".jpg", ".jpeg", ".jfif", ".jpe"}

# 图片没有 DPI 元数据时假定的分辨率（与常见屏幕/扫描默认一致）
DEFAULT_DPI = 96.0

# A4 纵向，单位 pt
A4_POINTS = (595.27559055, 841.88976378)

# 带长度字段、含帧参数的 SOF 标记（排除 DHT C4 / JPG C8 / DAC CC）
_SOF_MARKERS = {
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
}

# 没有长度字段、需要直接跳过的 JPEG 标记
_STANDALONE_MARKERS = {0x01, 0xD8, 0xD9} | set(range(0xD0, 0xD8))

PNG_SIG = b"\x89PNG\r\n\x1a\n"

# 页面尺寸模式
PAGE_MODES = ("dpi", "a4", "raw")


class PageError(Exception):
    """单张图片无法转成可嵌入 PDF 的图像。"""


class ConversionCancelled(Exception):
    """调用方要求中止（Ctrl+C / 停止按钮）。"""


# ============================ 数值与几何 ============================

def _num(v):
    """PDF 数字格式化：固定小数、去掉尾随 0，绝不出现科学计数法。"""
    s = "%.4f" % float(v)
    return s.rstrip("0").rstrip(".") if "." in s else s


def _geometry(px_w, px_h, dpi, page):
    """返回 (page_w, page_h, draw_w, draw_h, x, y)，单位 pt。

    dpi 模式：按图片自带 DPI 换算成物理尺寸（1 inch = 72 pt），这样 300 DPI
    的漫画页就是真实的 6.6 x 10 英寸，打印和阅读器都按原尺寸呈现。
    a4 模式：等比缩放并居中放进 A4。
    raw 模式：1 像素 = 1 pt（像素级定位，不看 DPI）。
    """
    if page not in PAGE_MODES:
        raise ValueError("page 必须是 %s 之一，收到 %r" % ("/".join(PAGE_MODES), page))
    if page == "raw":
        return float(px_w), float(px_h), float(px_w), float(px_h), 0.0, 0.0
    if page == "a4":
        pw, ph = A4_POINTS
        scale = min(pw / px_w, ph / px_h)
        dw, dh = px_w * scale, px_h * scale
        return pw, ph, dw, dh, (pw - dw) / 2, (ph - dh) / 2
    # dpi
    dx, dy = dpi
    pw = px_w * 72.0 / dx
    ph = px_h * 72.0 / dy
    return pw, ph, pw, ph, 0.0, 0.0


# ============================ JPEG 解析 ============================

def _exif_orientation(app1_payload):
    """从 APP1/Exif 段里读 IFD0 的 Orientation(0x0112)。

    只认这一个 tag，读不到就当 1（不旋转）。手机拍的照片几乎都带 EXIF，
    但大多数 orientation=1，不该因此触发重编码。
    """
    if not app1_payload.startswith(b"Exif\x00\x00"):
        return 1
    tiff = app1_payload[6:]
    if len(tiff) < 8:
        return 1
    if tiff[:2] == b"II":
        endian = "<"
    elif tiff[:2] == b"MM":
        endian = ">"
    else:
        return 1
    try:
        if struct.unpack_from(endian + "H", tiff, 2)[0] != 42:
            return 1
        ifd0 = struct.unpack_from(endian + "I", tiff, 4)[0]
        if ifd0 + 2 > len(tiff):
            return 1
        count = struct.unpack_from(endian + "H", tiff, ifd0)[0]
        for i in range(min(count, 512)):
            entry = ifd0 + 2 + 12 * i
            if entry + 12 > len(tiff):
                break
            tag, typ = struct.unpack_from(endian + "HH", tiff, entry)
            if tag == 0x0112 and typ == 3:  # SHORT
                return struct.unpack_from(endian + "H", tiff, entry + 8)[0] & 0xFFFF
    except (struct.error, IndexError):
        return 1
    return 1


def _exif_dpi(app1_payload):
    """从 APP1/Exif 读 XResolution/YResolution + ResolutionUnit，返回 (dx, dy) 或 None。"""
    if not app1_payload.startswith(b"Exif\x00\x00"):
        return None
    tiff = app1_payload[6:]
    if len(tiff) < 8:
        return None
    if tiff[:2] == b"II":
        endian = "<"
    elif tiff[:2] == b"MM":
        endian = ">"
    else:
        return None
    try:
        if struct.unpack_from(endian + "H", tiff, 2)[0] != 42:
            return None
        ifd0 = struct.unpack_from(endian + "I", tiff, 4)[0]
        if ifd0 + 2 > len(tiff):
            return None
        count = struct.unpack_from(endian + "H", tiff, ifd0)[0]
        res, unit = {}, 2
        for i in range(min(count, 512)):
            entry = ifd0 + 2 + 12 * i
            if entry + 12 > len(tiff):
                break
            tag, typ, n = struct.unpack_from(endian + "HHI", tiff, entry)
            if tag == 0x0128:  # ResolutionUnit
                unit = struct.unpack_from(endian + "H", tiff, entry + 8)[0]
            elif tag in (0x011A, 0x011B) and typ == 5 and n == 1:
                # RATIONAL：偏移量指向 num/den
                off = struct.unpack_from(endian + "I", tiff, entry + 8)[0]
                if off + 8 <= len(tiff):
                    num, den = struct.unpack_from(endian + "II", tiff, off)
                    if den:
                        res[tag] = num / den
        if not res:
            return None
        dx = res.get(0x011A) or res.get(0x011B)
        dy = res.get(0x011B) or res.get(0x011A)
        if not dx or not dy:
            return None
        if unit == 3:  # 厘米
            dx, dy = dx * 2.54, dy * 2.54
        return (dx, dy)
    except (struct.error, IndexError, ZeroDivisionError):
        return None


def jpeg_info(data):
    """解析 JPEG 头，返回 width/height/components/orientation/dpi。

    不是合法 JPEG 时抛 ValueError。不解码像素，只走标记段。
    """
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("不是 JPEG 文件（缺少 SOI 标记）")

    i, n = 2, len(data)
    info = None
    orientation = 1
    dpi = None
    while i < n - 1:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        i += 2
        if marker == 0xFF:          # 填充字节
            i -= 1
            continue
        if marker in _STANDALONE_MARKERS:
            continue
        if marker in (0xD9, 0xDA):  # EOI / SOS：帧参数一定在之前
            break
        if i + 2 > n:
            break
        seg_len = struct.unpack_from(">H", data, i)[0]
        if seg_len < 2:
            break
        payload = data[i + 2:min(i + seg_len, n)]

        if marker == 0xE0 and dpi is None:
            # JFIF APP0：units(0=无,1=dpcm,2=dpi) + Xdensity + Ydensity
            if payload[:5] == b"JFIF\x00" and len(payload) >= 12:
                units = payload[7]
                xd, yd = struct.unpack_from(">HH", payload, 8)
                if xd and yd:
                    if units == 1:
                        dpi = (xd * 2.54, yd * 2.54)
                    elif units == 2:
                        dpi = (float(xd), float(yd))
        elif marker == 0xE1:
            if orientation == 1:
                orientation = _exif_orientation(payload)
            if dpi is None:
                dpi = _exif_dpi(payload)
        elif marker in _SOF_MARKERS and info is None:
            if len(payload) >= 6:
                height, width, comps = struct.unpack_from(">HHB", payload, 1)
                info = {
                    "width": width,
                    "height": height,
                    "components": comps,
                    "progressive": marker == 0xC2,
                }
        i += seg_len

    if info is None or info["width"] <= 0 or info["height"] <= 0:
        raise ValueError("JPEG 缺少有效的 SOF 帧头")

    info["orientation"] = orientation or 1
    info["dpi"] = dpi or (DEFAULT_DPI, DEFAULT_DPI)
    return info


def _jpeg_colorspace(components):
    if components == 1:
        return "/DeviceGray", 1
    if components == 3:
        return "/DeviceRGB", 3
    return None, 0  # CMYK / 罕见通道数 → 不能直通


# ============================ PNG 解析 ============================

def png_chunks(data):
    """解析 PNG 的块，返回 dict：width/height/bit_depth/color_type/interlace/
    palette/trns/idat/dpi/colors。

    只做容器解析，不解压像素。不是 PNG 时抛 ValueError。
    """
    if not data.startswith(PNG_SIG):
        raise ValueError("不是 PNG 文件（签名不符）")
    i, n = len(PNG_SIG), len(data)
    ihdr = None
    plte = None
    trns = None
    idat = []
    phys = None
    exif = None
    while i + 8 <= n:
        length = struct.unpack_from(">I", data, i)[0]
        ctype = data[i + 4:i + 8]
        body = data[i + 8:i + 8 + length]
        if len(body) != length:
            break
        if ctype == b"IHDR":
            ihdr = struct.unpack_from(">IIBBBBB", body, 0)
        elif ctype == b"PLTE":
            plte = body
        elif ctype == b"tRNS":
            trns = body
        elif ctype == b"IDAT":
            idat.append(body)
        elif ctype == b"pHYs" and len(body) >= 9:
            ppu_x, ppu_y, unit = struct.unpack_from(">IIB", body, 0)
            if unit == 1 and ppu_x and ppu_y:      # 单位：米
                phys = (ppu_x * 0.0254, ppu_y * 0.0254)
        elif ctype == b"eXIf":
            exif = body
        elif ctype == b"IEND":
            break
        i += 12 + length

    if ihdr is None:
        raise ValueError("PNG 缺少 IHDR")
    width, height, depth, ctype_, comp, filt, interlace = ihdr
    if not idat:
        raise ValueError("PNG 缺少 IDAT")

    info = {
        "width": width,
        "height": height,
        "bit_depth": depth,
        "color_type": ctype_,
        "interlace": interlace,
        "palette": plte,
        "trns": trns,
        "idat": b"".join(idat),
        "dpi": phys or (DEFAULT_DPI, DEFAULT_DPI),
    }
    if exif:
        # PNG 的 eXIf 段里也可能带 Orientation；非 1 就必须摆正
        info["orientation"] = _exif_orientation(b"Exif\x00\x00" + exif)
    else:
        info["orientation"] = 1
    return info


def _png_colors(info):
    """返回 (colorspace_str, colors_per_pixel) 或 (None, 0) 表示不能直通。"""
    ct = info["color_type"]
    if ct == 0:
        return "/DeviceGray", 1
    if ct == 2:
        return "/DeviceRGB", 3
    if ct == 3:
        plte = info["palette"]
        if not plte or len(plte) % 3:
            return None, 0
        ncolors = len(plte) // 3
        if ncolors > 256:
            return None, 0
        return "[/Indexed /DeviceRGB %d <%s>]" % (ncolors - 1, plte.hex()), 1
    if ct in (4, 6):
        return ("/DeviceGray", 1) if ct == 4 else ("/DeviceRGB", 3)
    return None, 0


def png_can_passthrough(info):
    """8 位、非隔行、颜色类型受支持 → IDAT 可以原样嵌入。

    子位深（1/2/4 位）调色板图也试过 /Predictor 15，但 Poppler 对
    bpc<8 的 predictor 处理不可靠（实测渲染错色），因此一律走 Pillow 转码。
    """
    if info["bit_depth"] != 8 or info["interlace"] != 0:
        return False
    if info["color_type"] not in (0, 2, 3, 4, 6):
        return False
    if info["orientation"] != 1:
        return False
    cs, colors = _png_colors(info)
    return cs is not None and colors > 0


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def png_unfilter(raw, width, height, bpp):
    """按 PNG 规范（5 种过滤器）还原成裸像素行，每行 width*bpp 字节。

    逐行用局部 bytearray 操作，比直接索引 out 快一倍左右；
    真正的性能靠 png_split_alpha 的 Pillow 快路径，这里只是兜底。
    """
    rowlen = width * bpp
    out = bytearray(rowlen * height)
    prev = bytes(rowlen)
    src = 0
    for y in range(height):
        if src >= len(raw):
            raise ValueError("PNG 数据不完整")
        ft = raw[src]
        src += 1
        line = raw[src:src + rowlen]
        if len(line) < rowlen:
            raise ValueError("PNG 扫描行长度不足")
        src += rowlen
        base = y * rowlen
        if ft == 0:
            out[base:base + rowlen] = line
        elif ft == 1:
            row = bytearray(line)
            for i in range(bpp, rowlen):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
            out[base:base + rowlen] = row
        elif ft == 2:
            row = bytearray(rowlen)
            for i in range(rowlen):
                row[i] = (line[i] + prev[i]) & 0xFF
            out[base:base + rowlen] = row
        elif ft == 3:
            row = bytearray(line)
            for i in range(rowlen):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
            out[base:base + rowlen] = row
        elif ft == 4:
            row = bytearray(line)
            for i in range(rowlen):
                left = row[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, prev[i], upleft)) & 0xFF
            out[base:base + rowlen] = row
        else:
            raise ValueError("PNG 未知过滤器类型 %d" % ft)
        prev = out[base:base + rowlen]
    return bytes(out)


def _split_alpha_fast(pixels, w, h, bpp):
    """按行切片把交错像素拆成 base / alpha 两条裸扫描行。

    bpp=4（RGBA）：base 是 3 通道交错，alpha 单通道
    bpp=2（灰度+A）：base 单通道，alpha 单通道

    切片赋值交给 C 层做，比逐像素 Python 循环快约 100 倍。
    """
    base_bpp = bpp - 1
    rowlen = w * bpp
    base = bytearray(w * h * base_bpp)
    alpha = bytearray(w * h)
    bo = 0
    for y in range(h):
        off = y * rowlen
        row = pixels[off:off + rowlen]
        aoff = y * w
        if bpp == 4:
            b3 = bo + w * 3
            base[bo:b3:3] = row[0::4]
            base[bo + 1:b3:3] = row[1::4]
            base[bo + 2:b3:3] = row[2::4]
            alpha[aoff:aoff + w] = row[3::4]
        else:
            base[bo:bo + w] = row[0::2]
            alpha[aoff:aoff + w] = row[1::2]
        bo += w * base_bpp
    return bytes(base), bytes(alpha)


def _split_alpha_pillow(path, w, h, ct):
    """用 Pillow 解码后拆分，快路径。Pillow 不可用或结果尺寸不符时返回 None。"""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            im.load()
            mode = "LA" if ct == 4 else "RGBA"
            if im.mode != mode:
                im = im.convert(mode)
            if im.size != (w, h):
                return None
            buf = im.tobytes()
    except Exception:
        return None
    if len(buf) != w * h * (2 if ct == 4 else 4):
        return None
    return _split_alpha_fast(buf, w, h, 2 if ct == 4 else 4)


def png_split_alpha(info, path=None):
    """把 RGBA / 灰度+A 的 PNG 拆成 base 与 alpha 两条 zlib 流。

    返回 (base_zlib, alpha_zlib)。两条流都是**裸扫描行**（每行 width*bpp
    字节，行前不带 filter 字节），因此嵌入时不能加 /DecodeParms——
    带上 Predictor 15 会让阅读器把首字节当过滤类型读，整页错位。

    path 给出且 Pillow 可用时走快路径（解码交给 C，约快 20 倍）；
    否则退回纯标准库的 unfilter + 切片拆分，结果完全一致。
    """
    w, h = info["width"], info["height"]
    ct = info["color_type"]
    bpp = 2 if ct == 4 else 4

    split = _split_alpha_pillow(path, w, h, ct) if path is not None else None
    if split is None:
        raw = zlib.decompress(info["idat"])
        split = _split_alpha_fast(png_unfilter(raw, w, h, bpp), w, h, bpp)

    base, alpha = split
    return zlib.compress(base, 6), zlib.compress(alpha, 6)


# ============================ Pillow 兜底 ============================

_PILLOW_HINT = (
    "需要 Pillow 才能转换这种格式。安装方式：\n"
    "  Debian/Ubuntu: sudo apt install python3-pil\n"
    "  Fedora:        sudo dnf install python3-pillow\n"
    "  Arch:          sudo pacman -S python-pillow\n"
    "  pip:           pip install --user Pillow"
)


def _pillow_to_png_bytes(path):
    """用 Pillow 把任意图片转成 8 位 PNG 字节（供后面的 PNG 直通复用）。

    走 PNG 而不是 JPEG：无损、且转完还能按 IDAT 直通嵌入，
    不会在 PDF 里再叠加一次有损编码。

    返回 (png_bytes, dpi)。dpi 从源文件读（Pillow 转 PNG 时不一定带上），
    读不到就返回 None 交给上层用 DEFAULT_DPI。
    """
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise PageError("无法解码 %s：%s" % (path.name, _PILLOW_HINT)) from None

    try:
        with Image.open(path) as im:
            # 先取源 DPI 和 EXIF 朝向（转码会丢掉这些元数据）
            src_dpi = None
            try:
                d = im.info.get("dpi")
                if d and d[0] and d[1]:
                    src_dpi = (float(d[0]), float(d[1]))
            except (TypeError, ValueError, IndexError):
                src_dpi = None

            im = ImageOps.exif_transpose(im)
            im.load()
            mode = im.mode
            if mode in ("I", "I;16", "I;16B", "I;16L", "F"):
                # 16 位/浮点：PDF 直通只支持 8 位，降到 8 位灰度
                im = im.convert("L")
            elif mode == "P":
                # 调色板：有透明色就带 alpha，否则转 RGB
                im = im.convert("RGBA" if "transparency" in im.info else "RGB")
            elif mode == "1":
                im = im.convert("L")
            elif mode in ("CMYK", "YCbCr", "LAB", "HSV"):
                im = im.convert("RGB")
            elif mode not in ("L", "LA", "RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in mode else "RGB")
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=False)
            return buf.getvalue(), src_dpi
    except PageError:
        raise
    except Exception as e:
        raise PageError("无法解码 %s：%s: %s" % (path.name, type(e).__name__, e)) from None


# ============================ 单页解析 ============================

def page_payload(path):
    """把一张图片解析成可直接写进 PDF 的载荷 dict。

    返回：
      kind       "jpeg" / "png" / "png+alpha"
      data       主图像流（JPEG 原始字节，或 zlib 流）
      smask      alpha 的 zlib 流（仅 png+alpha）
      colorspace /DeviceGray、/DeviceRGB 或 [/Indexed ...]
      colors     /DecodeParms 的 Colors
      columns    /DecodeParms 的 Columns
      predictor  是否带 /Predictor 15
      width/height 像素尺寸
      dpi        (dx, dy)
      source     源文件路径（报错用）
    """
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise PageError("读取失败 %s：%s" % (path.name, e)) from None

    ext = path.suffix.lower()

    # 1) JPEG 直通
    if ext in JPEG_EXTS or data[:2] == b"\xff\xd8":
        try:
            info = jpeg_info(data)
        except ValueError:
            info = None
        if info is not None:
            cs, colors = _jpeg_colorspace(info["components"])
            if cs and info["orientation"] == 1:
                return {
                    "kind": "jpeg",
                    "data": data,
                    "smask": None,
                    "colorspace": cs,
                    "colors": colors,
                    "columns": 0,
                    "predictor": False,
                    "width": info["width"],
                    "height": info["height"],
                    "dpi": info["dpi"],
                    "source": path,
                }

    # 2) PNG 直通
    png = None
    if data.startswith(PNG_SIG):
        try:
            png = png_chunks(data)
        except ValueError:
            png = None
    if png is not None and png_can_passthrough(png):
        cs, colors = _png_colors(png)
        payload = {
            "kind": "png",
            "data": png["idat"],
            "smask": None,
            "colorspace": cs,
            "colors": colors,
            "columns": png["width"],
            "predictor": True,
            "width": png["width"],
            "height": png["height"],
            "dpi": png["dpi"],
            "source": path,
        }
        if png["color_type"] in (4, 6):
            base_z, alpha_z = png_split_alpha(png, path)
            payload["kind"] = "png+alpha"
            payload["data"] = base_z
            payload["smask"] = alpha_z
            payload["predictor"] = False
            payload["columns"] = 0
        return payload

    # 3) 兜底：Pillow 转 8 位 PNG，再按上面的规则直通
    png_bytes, src_dpi = _pillow_to_png_bytes(path)
    png = png_chunks(png_bytes)
    if not png_can_passthrough(png):
        raise PageError(
            "无法把 %s 转成可嵌入的 8 位 PNG（位深 %d、颜色类型 %d）"
            % (path.name, png["bit_depth"], png["color_type"])
        )
    cs, colors = _png_colors(png)
    payload = {
        "kind": "png",
        "data": png["idat"],
        "smask": None,
        "colorspace": cs,
        "colors": colors,
        "columns": png["width"],
        "predictor": True,
        "width": png["width"],
        "height": png["height"],
        # 转码后的 PNG 通常不带 pHYs，优先用源文件读到的 DPI
        "dpi": src_dpi or png["dpi"],
        "source": path,
        "transcoded": True,
    }
    if png["color_type"] in (4, 6):
        base_z, alpha_z = png_split_alpha(png, path)
        payload["kind"] = "png+alpha"
        payload["data"] = base_z
        payload["smask"] = alpha_z
        payload["predictor"] = False
        payload["columns"] = 0
    return payload


# ============================ PDF 写出 ============================

class _Writer:
    """极简 PDF 对象写出器：按需分配对象号，最后统一写 xref。

    对象号不必连续：未使用的号在 xref 里写成合法的空闲项（带链表），
    因此不需要为了"占位"而写空对象。
    """

    def __init__(self, f):
        self.f = f
        self.offsets = {}
        self.next_num = 1
        self._write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

    def _write(self, b):
        self.f.write(b if isinstance(b, bytes) else b.encode("ascii"))

    def reserve(self):
        n = self.next_num
        self.next_num += 1
        return n

    def obj(self, num, body):
        self.offsets[num] = self.f.tell()
        self._write(b"%d 0 obj\n" % num)
        self._write(body)
        self._write(b"\nendobj\n")

    def stream(self, num, dict_body, data):
        """写一个流对象。dict_body 是 `<<` 之后、`>>` 之前的内容，不含收尾的 >>。"""
        self.offsets[num] = self.f.tell()
        self._write(b"%d 0 obj\n" % num)
        self._write(dict_body)
        self._write(b" /Length %d >>\nstream\n" % len(data))
        self._write(data)
        self._write(b"\nendstream\nendobj\n")

    def finish(self, root_num, info_num=None):
        size = self.next_num
        xref_off = self.f.tell()
        free = sorted(n for n in range(1, size) if n not in self.offsets)
        # 空闲对象链：entry 0 → 第一个空闲，最后一个空闲 → 0
        chain = {n: (free[i + 1] if i + 1 < len(free) else 0) for i, n in enumerate(free)}
        self._write(b"xref\n0 %d\n" % size)
        self._write(b"0000000000 65535 f \n")
        for num in range(1, size):
            if num in self.offsets:
                self._write(b"%010d 00000 n \n" % self.offsets[num])
            else:
                self._write(b"%010d 65535 f \n" % chain[num])
        self._write(b"trailer\n<< /Size %d /Root %d 0 R" % (size, root_num))
        if info_num:
            self._write(b" /Info %d 0 R" % info_num)
        self._write(b" >>\nstartxref\n%d\n%%%%EOF\n" % xref_off)


def _default_mode():
    """按当前 umask 推算普通文件的权限（mkstemp 会强制 0600）。

    不修这一步，生成的 PDF 会是 `-rw-------`，同机其他用户
    或共享目录下的协作者都读不了。
    """
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def build_pdf(image_paths, output_pdf, page="dpi", progress=None,
              should_cancel=None, title=None):
    """把 image_paths 按顺序合成多页 PDF，原子写入 output_pdf。

    参数：
      page          "dpi"（按图片 DPI，默认）/ "a4"（A4 等比居中）/ "raw"（1px=1pt）
      progress      callable(done, total, name)，逐页回调
      should_cancel callable() -> bool，返回 True 时中断并清理
      title         PDF 标题元数据（默认取输出文件名）

    返回 dict：pages / size / passthrough / transcoded / output。
    抛 ConversionCancelled / PageError / OSError / ValueError。
    """
    image_paths = [Path(p) for p in image_paths]
    if not image_paths:
        raise ValueError("没有图片可转换")
    if page not in PAGE_MODES:
        raise ValueError("page 必须是 %s 之一，收到 %r" % ("/".join(PAGE_MODES), page))

    output_pdf = Path(output_pdf)
    output_pdf.parent.mkdir(parents=True, exist_ok=True)

    # 立刻删掉旧 PDF：转换中途任何异常都不能让旧文件被误判成本次成功
    if output_pdf.exists():
        output_pdf.unlink()

    total = len(image_paths)
    # 同目录临时文件，保证 os.replace 是原子操作（不跨文件系统）
    fd, tmp_name = tempfile.mkstemp(prefix=".i2p_", suffix=".pdf", dir=str(output_pdf.parent))
    os.close(fd)
    tmp_pdf = Path(tmp_name)

    pages_written = 0
    transcoded = 0
    try:
        with open(tmp_pdf, "wb") as f:
            w = _Writer(f)
            catalog_num = w.reserve()
            pages_num = w.reserve()
            kids = []

            for idx, src in enumerate(image_paths):
                if should_cancel and should_cancel():
                    raise ConversionCancelled()
                p = page_payload(src)
                pw, ph, dw, dh, x, y = _geometry(p["width"], p["height"], p["dpi"], page)

                page_num = w.reserve()
                content_num = w.reserve()
                image_num = w.reserve()
                smask_num = w.reserve() if p["smask"] else None
                kids.append(page_num)

                res = "/XObject << /Im0 %d 0 R >>" % image_num
                w.obj(page_num, (
                    "<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %s %s] "
                    "/Resources << %s >> /Contents %d 0 R >>"
                    % (pages_num, _num(pw), _num(ph), res, content_num)
                ).encode("ascii"))

                content = ("q\n%s 0 0 %s %s %s cm\n/Im0 Do\nQ\n"
                           % (_num(dw), _num(dh), _num(x), _num(y))).encode("ascii")
                w.obj(content_num,
                      b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")

                img = ("<< /Type /XObject /Subtype /Image /Width %d /Height %d "
                       "/ColorSpace %s /BitsPerComponent 8 /Filter /%s"
                       % (p["width"], p["height"], p["colorspace"],
                          "DCTDecode" if p["kind"] == "jpeg" else "FlateDecode"))
                if p["predictor"]:
                    img += (" /DecodeParms << /Predictor 15 /Colors %d "
                            "/BitsPerComponent 8 /Columns %d >>"
                            % (p["colors"], p["columns"]))
                if smask_num:
                    img += " /SMask %d 0 R" % smask_num
                w.stream(image_num, img.encode("ascii"), p["data"])

                if smask_num:
                    mask = ("<< /Type /XObject /Subtype /Image /Width %d /Height %d "
                            "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode"
                            % (p["width"], p["height"])).encode("ascii")
                    w.stream(smask_num, mask, p["smask"])

                if p.get("transcoded"):
                    transcoded += 1
                pages_written += 1
                if progress:
                    progress(pages_written, total, src.name)
                del p

            kids_s = " ".join("%d 0 R" % k for k in kids)
            w.obj(catalog_num, b"<< /Type /Catalog /Pages %d 0 R >>" % pages_num)
            w.obj(pages_num, ("<< /Type /Pages /Kids [%s] /Count %d >>"
                              % (kids_s, pages_written)).encode("ascii"))
            # 文档信息（标题用 UTF-16BE，带 BOM，中文不乱码）
            info_num = w.reserve()
            doc_title = title if title is not None else output_pdf.stem
            title_hex = b"\xfe\xff" + doc_title.encode("utf-16-be")
            w.obj(info_num, b"<< /Title <" + title_hex.hex().encode("ascii")
                  + b"> /Producer (images-to-pdf linux) >>")

            w.finish(catalog_num, info_num)

        os.replace(tmp_pdf, output_pdf)
        tmp_pdf = None
        # mkstemp 固定 0600，改回遵循 umask 的普通文件权限
        try:
            os.chmod(output_pdf, _default_mode())
        except OSError:
            pass
    finally:
        if tmp_pdf is not None and tmp_pdf.exists():
            try:
                tmp_pdf.unlink()
            except OSError:
                pass

    return {
        "pages": pages_written,
        "size": output_pdf.stat().st_size,
        "passthrough": pages_written - transcoded,
        "transcoded": transcoded,
        "output": str(output_pdf),
    }
