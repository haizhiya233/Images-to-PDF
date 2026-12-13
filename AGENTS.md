# PROJECT KNOWLEDGE BASE

**Generated:** 2026-09-30  
**Baseline commit:** e279d5b (state described here)  
**Branch:** main (Linux work lives on `linux`)

## OVERVIEW

Two builds in one repo. The **Windows** build (`folder_to_pdf.py`) is a stdlib-only CLI that
merges image folders into multi-page PDFs by shelling out to IrfanView 64's `/multipdf`;
`launcher.py` optionally downloads IrfanView to a throwaway `%TEMP%` cache. The **Linux**
build (`folder_to_pdf_linux.py` + `pdf_writer.py`) writes the PDF itself and embeds JPEG/PNG
bytes as-is — 1.00x output size, zero re-encoding, stdlib-only for JPEG/PNG.

## STRUCTURE

```
Images-to-PDF/
├── folder_to_pdf.py        # Windows 版：TUI + 并行批量 + IrfanView 调用
├── launcher.py             # 便携启动器：下载/解压 IrfanView 缓存
├── folder_to_pdf_linux.py  # Linux 版：CLI + 并行批量（不依赖 IrfanView）
├── pdf_writer.py           # Linux 版的 PDF 写出器：JPEG/PNG 零重编码直通
├── run.sh                  # Linux 快速启动：找 python3 + 版本检查 + 转发参数
├── test_folder_to_pdf.py   # Windows 版 unittest 套件（41 tests）
├── test_linux.py           # Linux 版 unittest 套件（88 tests）
├── README.md               # comprehensive usage docs (zh)
├── AGENTS.md               # this file
└── LICENSE                 # MIT
```

Flat modules — no packages, no subdirectories.

**Two independent builds.** `folder_to_pdf.py` (Windows, IrfanView `/multipdf`) and
`folder_to_pdf_linux.py` + `pdf_writer.py` (Linux, self-written PDF) share nothing but
naming conventions and the natural-sort/collect-images logic, which is duplicated on
purpose: the Windows one must stay dependency-free and IrfanView-shaped, while the Linux
one owns its PDF byte layout. Do not try to unify them into one module.

## CODE MAP

### folder_to_pdf.py (Main Module)

| Symbol | Type | Location | Refs | Role |
|--------|------|----------|------|------|
| `main` | func | :523 | 1 | console loop (non-closing); argparse `--irfanview-path`/folder |
| `convert_folder` | func | :452 | 1 | dispatcher: subdirs-with-images → batch, else single PDF; **applies compression INI** |
| `convert_folder_batch` | func | :416 | 1 | ThreadPoolExecutor(MAX_WORKERS), live TUI grid |
| **class TUIProgressGrid** | class | :375 | 1 | renders progress, percentage, ETA, emoji grid |
| `convert_single_folder` | func | :324 | 1 | per-folder conversion via `executor.submit`; prints the failure reason on ❌ |
| `subfolders_with_images` | func | :365 | 2 | image-bearing subdirs, natural-sorted |
| `prompt_folder` | func | :306 | 1 | drag-and-drop prompt; exits on `exit`/`quit`/`q`/empty |
| `build_multipdf_cmd` | func | :280 | 2 | **shell STRING** + `/ini=`; filelist fallback when `len(cmd) > limit` (default `CMD_LENGTH_LIMIT`) |
| `collect_images` | func | :266 | 2 | image gather, top-level only, natural sort |
| `apply_pdf_compression` | func | :238 | 1 | atomically writes tool-owned `i_viewNN.ini` (`[PDF]` Compr* keys) |
| `check_pdf_plugin` | func | :221 | 1 | requires `Plugins/PDF.dll` |
| `resolve_irfanview` | func | :139 | 1 | 5-strategy detection; cached to `_irfanview_cache` |
| `ini_encoding` | func | :129 | 2 | `mbcs` on Windows, else system default; shared by INI + filelist writers |
| `natural_key` | func | :121 | 2 | numeric-aware sort key (`2` before `10`) |
| `_safe_print` | func | :112 | 1 | emoji-safe `print` for every status line (see encoding note below) |
| `_setup_console` | func | :97 | 1 | widens stdout/stderr `errors`; called at top of `main()` |
| `set_irfanview_override` | func | :87 | 1 | portable path injection; sets `_irfanview_override` **and invalidates `_irfanview_cache`** |
| **class TaskStatus** | enum-like | :81 | - | status emoji constants (⏳/✅/❌) |

### launcher.py (Portable Mode)

| Symbol | Type | Location | Role |
|--------|------|----------|------|
| `DEFAULT_VERSION` | const | :26 | IrfanView version string, part of the download URL |
| `IVIEW_URL` / `PLUGINS_URL` | const | :27 / :28 | official `irfanview.info` ZIP templates |
| `VERSION_SHA256` | const | :30 | `{version: (main_zip_sha, plugins_zip_sha)}`; unknown version **must** require `--no-verify` |
| `SCRIPT_DIR` / `EXE_NAME` | const | :37 / :38 | script dir; `i_view64.exe` |
| `cache_dir` | func | :41 | `%TEMP%\Images-to-PDF\irfanview`, fallback `~/.local/share/...` when no `%TEMP%` |
| `cleanup_cache` | func | :53 | idempotent `rmtree` of cache root |
| `ensure_irfanview` | func | :62 | returns exe path; download → verify → extract → relocate DLLs; falls back to stale cache if download fails |
| `_download_verified` | func | :123 | fetch, detect anti-bot interstitial, SHA-256 check, write |
| `_fetch` | func | :148 | urllib GET with UA + optional `Referer` |
| `_extract_download_url` | func | :158 | pulls the real href out of the interstitial page |
| `_extract_zip` | func | :168 | zip-slip guard: every member must `.relative_to(dest_dir.resolve())` |
| `_relocate_plugin_dlls` | func | :182 | moves root-level DLLs (incl. `PDF.dll`) into `Plugins/` |
| `run_main` | func | :198 | `subprocess.call([sys.executable, folder_to_pdf.py, --irfanview-path, exe])` |
| `main` | func | :209 | argparse; `try/finally` guarantees cache cleanup unless `--keep-cache` / `--download-only` |

### pdf_writer.py (Linux PDF writer)

Pure stdlib except an **optional** Pillow import (guarded, never required for JPEG/PNG).

| Symbol | Type | Role |
|--------|------|------|
| `png_chunks(data)` | func | splits a PNG into `{IHDR, PLTE, tRNS, IDAT...}`; rejects interlaced |
| `png_unfilter(raw, w, h, bpp)` | func | reverses PNG filters 0-4 into raw scanlines |
| `_split_alpha_fast(pixels, w, h, bpp)` | func | slice-assign base/alpha out of RGBA/LA — ~100x faster than per-pixel |
| `_split_alpha_pillow(path, w, h, ct)` | func | same split via Pillow `convert("LA"/"RGBA")`; `None` if dims mismatch |
| `png_split_alpha(info, path=None)` | func | base+alpha streams; fast path when `path` + Pillow available, else unfilter fallback |
| `jpeg_info(data)` | func | SOF marker scan → `(width, height, components)`; also applies EXIF orientation |
| `_pillow_to_png_bytes(path)` | func | transcode non-JPEG/PNG → **returns `(png_bytes, dpi)`**; reads DPI *before* `exif_transpose` |
| `page_payload(path)` | func | per-file dispatch → `{"kind": "jpeg"|"png", "data", "dpi", ...}` |
| `_geometry(px_w, px_h, dpi, page)` | func | page box + draw rect for `dpi`/`a4`/`raw`; raises on unknown mode |
| `_default_mode()` | func | `0o666 & ~umask` — `mkstemp` would otherwise pin output to 0600 |
| `build_pdf(payloads, output, page, title)` | func | assembles the PDF and writes it atomically via `os.replace` |
| `_check_pillow()` | func | `(bool, version_or_None)` |

**PNG `/Columns` gotcha:** the value is the **number of samples per row = image width**,
not `width * colors`. Grayscale/palette hid the bug; RGB PNGs rendered garbage from row 2
on (134080/134400 pixels wrong). Verified fixed with `pdfimages -png`.

**Alpha split gotcha:** when embedding with `predictor=False` / no `/DecodeParms`, the alpha
and base streams must be **raw scanlines with no filter byte**. Leaving the `0` prefix from
the unfilter step shifts every row by one pixel.

### folder_to_pdf_linux.py (Linux CLI)

| Symbol | Role |
|--------|------|
| `TaskStatus` | `PENDING="⏳"` `OK="✅"` `FAIL="❌"` |
| `_setup_console()` / `_safe_print()` | same emoji-safety contract as the Windows build |
| `natural_key(name)` | numeric-aware sort key |
| `_display_width(text)` | CJK counts as 2 columns (grid alignment) |
| `human_size(n)` | decimal units |
| `collect_images(folder)` | top-level only, natural-sorted |
| `subfolders_with_images(folder)` | image-bearing subdirs, natural-sorted |
| `_safe_stem(name)` / `_unique_path(path)` | filename sanitising; appends `(2)`, `(3)` |
| **class ProgressGrid** | `_bar` / `_eta` / `_render` / `summary`; TTY redraws in place (`\x1b[%dA` + `\x1b[2K`), non-TTY prints one line per completion |
| `convert_one(folder, output_pdf, page, quiet)` | single folder → one PDF |
| `convert_folder(folder, output_dir, page, batch, overwrite, dry_run)` | → `(ok, fail)` |
| `prompt_folder()` | interactive prompt; EOF → `None` (exit) |
| `build_parser()` / `main(argv)` | CLI: `folder` `-o` `-d` `--batch` `--page {dpi,a4,raw}` `--overwrite` `--dry-run` `-j` |

**Batch trigger must stay `if batch or subs:`** (matching the Windows build) — *not*
`if batch or (subs and not top_images)`, which silently degraded to a single PDF whenever
the parent folder also held loose images. Loose parent images only produce a warning.

### run.sh (Linux launcher wrapper)

A pure forwarder: locate itself, find `python3`, check the version, `exec "$PY" "$MAIN" "$@"`.
No conversion logic lives here — keep it that way.

| Rule | Why |
|---|---|
| Use `$0`, **not** `${BASH_SOURCE[0]}` | The latter is bash-only; `sh run.sh` / `dash run.sh` die with `Bad substitution`. The script is POSIX sh on purpose. |
| Resolve symlinks in a loop capped at 40 | So `ln -s "$PWD/run.sh" ~/.local/bin/i2p` works; the cap stops a cyclic link from hanging. |
| **Never `cd` to the script directory** | Python adds the script's own dir to `sys.path`, so `import pdf_writer` already works; staying put keeps the user's relative paths resolving against their shell's cwd. |
| `set -eu` only — no `set -o pipefail` | `pipefail` is not POSIX. |

## CONVENTIONS

- Flat modules; NO packages/subpackages.
- User-editable config block at top of each entry script: Windows `OUTPUT_DIR`, `MAX_WORKERS`,
  `GRID_WIDTH`, `PDF_COMPRESSION`, `PDF_INI_DIR`; Linux `OUTPUT_DIR`, `MAX_WORKERS`,
  `GRID_WIDTH`, `PAGE_MODE`.
- **Windows build: no third-party deps at all.** **Linux build: stdlib + *optional* Pillow**
  (JPEG/PNG need none; Pillow only unlocks WebP/BMP/TIFF/GIF/AVIF and the fast alpha path).
  Never make Pillow a hard requirement in `pdf_writer.py`.
- Tests use `unittest`, not pytest.
- Console output is Chinese (zh-CN) — keep it localized.
- snake_case, one responsibility per function.
- Global state (Windows only): `_irfanview_cache`, `_irfanview_lock` (thread-safe), `_irfanview_override` (setting it clears the cache).

## PDF OUTPUT SIZE (the `/ini=` mechanism)

IrfanView's PDF plugin defaults to `ComprColor=1` = **Flate / zlib lossless**: it decodes
each JPEG to raw RGB (72.9 MB for a 3976x6114 page) and re-compresses to ~17 MB. On
manga/screentone content that is a **4x–17x bloat with zero quality gain** — lossless LZ
cannot compress dithered line art the way lossy DCT can.

The plugin has **no CLI switch** for this, but reads it from an INI: section `[PDF]`, keys
`ComprColor` / `ComprGray` / `ComprBW`. It also honours `/ini="Folder"` to relocate INI
read/write, which **takes precedence** over the INI beside the exe and needs no admin rights.
`apply_pdf_compression()` writes that INI; `build_multipdf_cmd()` injects `/ini=` into both
the direct and the filelist branch (and counts it in the length budget).

| `PDF_COMPRESSION` | Plugin setting | Measured vs source |
|---|---|---|
| 1 | Flate lossless (plugin default) | 4.63x |
| **2 (default)** | **JPEG q95** | **1.14x** |
| 3 | JPEG q80 | 0.89x |
| 4 | JPEG q65 | 0.79x |
| 5 | JPEG q40 | 0.44x |

Measured on 1988x3057 q80 comic pages (1.10 MB source): Flate → 5.07 MB, q95 → 1.25 MB.
Real case: 158 MB of JPEGs had been producing 2.6 GB of PDFs.

**These values are undocumented by IrfanView** — determined empirically by running the real
plugin and parsing output `/Filter`. Section/key names were recovered by disassembling
`PDF.dll` (x64 `lea rcx, [0x22b126]` → `"PDF"`, then the three `Compr*` keys). Verified:
`/ini=` works before *or* after `/multipdf=`; paths with spaces are fine; the plugin does
**not** write the INI back during `/multipdf`, so N concurrent IrfanView processes sharing
one INI is safe — hence one call before the thread pool, not per folder. Rewritten every
run because the launcher wipes its cache on exit.

**Not implemented — lossless passthrough:** embedding the original JPEG bytes as
`/DCTDecode` gives exactly 1.00x at zero quality loss (prototype verified), but needs a
custom PDF writer for every non-JPEG format the tool accepts (multi-frame TIFF, animated
GIF, CMYK/16-bit PNG). Poor trade against q95's 1.14x.

## ANTI-PATTERNS (THIS PROJECT)

- **NEVER pass a list to `subprocess.run` for the IrfanView call.** Windows `list2cmdline` escapes embedded quotes and silently breaks `/multipdf=(...)`. The command MUST be a string run with `shell=True`.
- **NEVER recurse into subfolders** in `collect_images` — it uses `folder.iterdir()` (top-level only). Recursion is handled separately via batch mode on the parent folder.
- **NEVER remove the `shell=True`** on the `subprocess.run(cmd, ...)` call.
- **NEVER drop the `/ini=` argument** in `build_multipdf_cmd()`. Without it IrfanView falls back to the plugin default (Flate lossless) and output PDFs balloon 4-17x. If output size suddenly explodes, check this first.
- **NEVER rename the generated INI to anything but `i_view64.ini` / `i_view32.ini`.** IrfanView matches the filename to the exe bitness; IrfanView's own docs state the name must not be changed.
- **NEVER remove the `_irfanview_lock`** in `resolve_irfanview()` — multiple threads may call it during batch; lock ensures first caller initializes cache, others wait.
- Do NOT add third-party deps to the **Windows** build (natsort, Pillow, PyPDF2, tqdm) — stdlib only. On the **Linux** build Pillow is allowed but must stay optional (`_check_pillow()` gates it).
- **NEVER reuse a SHA-256 for another IrfanView version** — add the version to `VERSION_SHA256`, or require explicit `--no-verify`.
- **NEVER print a status line with raw `print()`** if it contains ⏳/✅/❌/✓ — use `_safe_print()`. A redirected run on a zh-CN console encodes to GBK, and the failure happens *inside* an `except` block, replacing the real error message with `UnicodeEncodeError`.
- **NEVER delete the temp filelist outside a `finally`** in `convert_folder()`. `subprocess.run` can raise (`TimeoutExpired`, `OSError`) rather than return, and the file would leak in `%TEMP%`.
- **NEVER write PNG `/Columns` as `width * colors`** — it is samples per row = **width**. Grayscale hides the bug; RGB pages corrupt from row 2.
- **NEVER emit a filter byte into a `predictor=False` PNG stream.** The base/alpha `/SMask` split must be raw scanlines, or every row shifts one pixel.
- **NEVER verify PDF images with `pdftoppm`/rendering** — it resamples and gives false positives/negatives. Use `pdfimages -png out.pdf prefix` and compare extracted pixels byte-for-byte.
- **NEVER let `mkstemp` decide the output file's mode** — it pins 0600. `_default_mode()` restores `0o666 & ~umask` after `os.replace`.

## UNIQUE STYLES

- **IrfanView path cached in memory** (`_irfanview_cache` + `Lock`), detected once per process — unlike the launcher's `%TEMP%` cache, leaves no disk residue.
- **Batch = `ThreadPoolExecutor` + `as_completed()`**; each completion mutates `grid.results[idx]` and re-renders percentage/ETA/emoji. Completion order, not submission order.
- **Natural sort** without natsort: `re.split(r"(\d+)", name)`, digits cast to `int`, alpha lowercased.
- **IrfanView detection order** (first hit wins): desktop `.lnk` target → `Program Files` 64/32 → `PATH` → `HKCU\Software\IrfanView` registry. The `.lnk` path is first because installs often live outside `Program Files`.
- **Filelist fallback** when the command exceeds `CMD_LENGTH_LIMIT` (3800, vs cmd.exe's 8191): temp `.txt` in `mbcs` (Chinese paths), deleted in a `finally` so a timeout cannot leak it.
- **Console output is Chinese**, including error text and the compression level line.
- **Emoji safety:** status lines go through `_safe_print()`, and `_setup_console()` widens `errors` on stdout/stderr. Interactive cmd renders emoji via `WriteConsoleW`, but a redirected/piped run on a zh-CN locale would otherwise raise `UnicodeEncodeError` **from inside an `except` block** and mask the real error.

## COMMANDS

```bash
# --- tests / compile (any OS) ---
python -m unittest test_folder_to_pdf -v          # 41 tests, Windows build
python -m unittest test_linux -v                  # 88 tests, Linux build
python -m py_compile folder_to_pdf.py launcher.py test_folder_to_pdf.py \
                      folder_to_pdf_linux.py pdf_writer.py test_linux.py

# --- Windows build ---
python folder_to_pdf.py                          # interactive: drag folder, Enter
python folder_to_pdf.py "D:\MyFolder"            # non-interactive
python folder_to_pdf.py --irfanview-path <exe>   # force a specific IrfanView

python launcher.py                               # portable: fetch IrfanView, then run
python launcher.py --update                      # force re-download
python launcher.py --download-only               # populate cache, don't run
python launcher.py --keep-cache                  # skip exit-time cleanup
python launcher.py --cleanup                     # purge cache and exit
python launcher.py --no-verify                   # skip SHA-256 (unknown version)

# --- Linux build ---
./run.sh                                         # same as below; finds python3 itself
python3 folder_to_pdf_linux.py                   # interactive
python3 folder_to_pdf_linux.py ~/manga/vol01     # one folder
python3 folder_to_pdf_linux.py ~/manga --batch   # one PDF per subfolder
python3 folder_to_pdf_linux.py ~/img -o out.pdf  # explicit output file
python3 folder_to_pdf_linux.py ~/img -d ~/out    # explicit output dir
python3 folder_to_pdf_linux.py ~/img --page a4   # dpi (default) | a4 | raw
python3 folder_to_pdf_linux.py ~/img --dry-run   # list what would convert
python3 folder_to_pdf_linux.py ~/img -j 4        # batch concurrency
```

**Verification of PDF image fidelity** (the only trustworthy method):

```bash
pdfimages -png out.pdf /tmp/x && compare pixel arrays   # NOT pdftoppm
```

## CONFIGURATION

Constants at top of `folder_to_pdf.py` (Windows):

```python
OUTPUT_DIR = Path.home() / "Desktop" / "PDF_Output"           # override if needed
MAX_WORKERS = 16                                            # batch threads
GRID_WIDTH = 8                                              # TUI cells per row
PDF_COMPRESSION = 2                                         # 1=Flate 2=q95 3=q80 4=q65 5=q40
PDF_INI_DIR = Path(__file__).parent / ".irfanview_ini"      # tool-owned IrfanView INI dir
CMD_LENGTH_LIMIT = 3800                                     # > this many chars → filelist=
```

Constants at top of `folder_to_pdf_linux.py` (Linux; each also has a CLI override):

```python
OUTPUT_DIR = Path.home() / "PDF_Output"      # -d / -o override
MAX_WORKERS = min(8, os.cpu_count() or 4)    # -j override
GRID_WIDTH = 8
PAGE_MODE = "dpi"                            # --page override
```

`.irfanview_ini/` is created at runtime and **is** covered by `.gitignore` (as are
`__pycache__/` and `*.py[cod]`). `CMD_LENGTH_LIMIT` sits well under cmd.exe's ~8191-char
ceiling on purpose, leaving room for long/Unicode paths.

## NOTES FOR MAINTAINERS

- **The Windows build is Windows-only in production.** WSL/Linux can only run its unit tests — no IrfanView, no `mbcs`, no `winreg`, no PowerShell `.lnk` resolution. The Linux build is the supported path everywhere else.
- **Anti-bot trap:** official `irfanview.info` `/files/*.zip` URLs return an HTML "Click again to start Download" page first. `_download_verified` detects it and re-fetches the real href with a `Referer` header. Do not "simplify" this away.
- **Stale-cache fallback:** if download fails but a previous cache exists, `ensure_irfanview` uses it rather than failing outright.
- **DLL relocation:** the plugins ZIP puts `PDF.dll` at its root; `_relocate_plugin_dlls` moves root-level DLLs into `Plugins/` or IrfanView will not find them.
- **zip-slip guard:** `_extract_zip` validates every member against `dest_dir.resolve()` before `extractall`. Keep the `relative_to` check.
- **Tests import via `importlib`** from a relative path so they run on Linux; keep test logic host-agnostic and patch module globals (`OUTPUT_DIR`, `PDF_INI_DIR`, `PDF_COMPRESSION`) with save/restore rather than writing into the repo.
- **LSP caveat:** an LSP reports false "instance variable not initialized" / "cannot assign to ModuleType" errors on this codebase — that is the established `setUp` + `importlib` pattern, not a real defect.
- **PNG interlaced is rejected on purpose** (`png_chunks` raises). Adam7 interlacing is rare in scanned/comic sources; decoding it by hand is not worth it. Pillow transcodes it into a non-interlaced PNG when installed.
- **Transcode DPI must be read before `exif_transpose`.** `Image.open(...).info["dpi"]` carries the source DPI; after transposing and re-saving to PNG the metadata is gone, so the page would fall back to 96 DPI (an EXIF-rotated 300 DPI page silently shrank).
- **`_geometry` must reject unknown page modes** — it raises `ValueError("page 必须是 %s 之一，收到 %r")`. Do not silently fall back to `dpi`.
- **Batch concurrency on Linux defaults to `min(8, cpu_count)`**, not 16: the Linux path is CPU-bound (zlib/Pillow) rather than process-spawn-bound, so more threads stop helping.

## TEST COVERAGE

**Windows — 41 tests, `test_folder_to_pdf.py`:**
- Natural sort (numeric, case-insensitive)
- Image collection (top-level only, extension filter, natural sort)
- Command building — short direct **and** filelist fallback, both carrying `/ini=`. The two
  branches are selected via the `limit` argument (`limit=1` / `limit=10**6`), **not** by
  crafting paths near 3800 chars: that made the test pass or fail depending on the machine's
  username/install path length.
- Subfolder detection for batch mode
- IrfanView override mechanism (including that clearing the override re-probes)
- Failed conversion cannot be mistaken for a stale PDF
- **`subprocess.run` raising (`TimeoutExpired`/`OSError`) still deletes the temp filelist**
- ZIP path traversal rejection; unknown launcher version requires `--no-verify`
- `ini_encoding()` returns a codec Python can resolve
- `apply_pdf_compression()` — INI name follows exe bitness (`i_view64`/`i_view32`), contains `[PDF]` + all three `Compr*` keys, creates its dir, leaves no `.tmp` residue
- Invalid `PDF_COMPRESSION` (0/6/99/-1) raises `ValueError` and writes no INI
- `prompt_folder()` maps stdin EOF to exit (regression: EOF used to spin `main()` forever)
- Batch mode warns when the parent folder also has top-level images
- `launcher --download-only` keeps the cache; a normal run still cleans it
- `convert_single_folder()` reports the returncode/stderr or exception text on failure

**Linux — 88 tests, `test_linux.py`** (Pillow-dependent cases auto-skip):
`TestNaturalKey` `TestCollect` `TestNaming` `TestHumanSize` `TestPngParsing`
`TestPngUnfilter` `TestSplitAlpha` `TestJpegParsing` `TestGeometry` `TestPdfStructure`
`TestConvertFolder` `TestPromptAndCli` `TestProgressGrid` `TestConsoleSafety`.
Covers PNG chunk parsing / filter reversal / alpha split (both the Pillow fast path and the
stdlib fallback must produce **identical** zlib bytes), JPEG SOF + EXIF orientation, page
geometry for all three modes, PDF structure, atomic write, concurrency, CLI and console
emoji safety. Helpers `_png_bytes()` / `_real_png()` / `_real_jpeg()` build fixtures without
requiring Pillow.

**Untested by design:** anything requiring the real IrfanView binary. The `/ini=` mechanism
was verified manually end-to-end (real `cmd.exe` + real plugin, exe-adjacent INI deliberately
set to Flate to prove `/ini` precedence).
