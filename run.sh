#!/usr/bin/env bash
# Images-to-PDF（Linux 版）快速启动脚本
#
# 用法：
#   ./run.sh                      交互模式（拖入/粘贴文件夹路径，回车开始）
#   ./run.sh ~/漫画/第01卷         直接转换单个文件夹
#   ./run.sh ~/漫画 --batch        每个子文件夹各生成一个 PDF
#   ./run.sh ~/图 --page a4        每页 A4 等比居中
#   ./run.sh --help                查看全部参数
#
# 本脚本只负责找到 python3 并转发参数，所有转换逻辑都在 folder_to_pdf_linux.py 里。
# 故意写成 POSIX sh 也能跑的语法，这样 `bash run.sh`、`sh run.sh`、`./run.sh` 都行。

set -eu

# ---------- 定位脚本自身所在目录（兼容软链接） ----------
# 用 $0 而非 ${BASH_SOURCE[0]}：后者是 bash 专有变量，`sh run.sh` 会直接报
# Bad substitution。$0 在 sh/bash 里都有。
resolve_self() {
    target=$1
    # 先把相对路径变成绝对路径
    case $target in
        /*) ;;
        *) target="$(pwd)/$target" ;;
    esac
    # 逐层解软链接（最多 40 层，防止循环链接把脚本挂死）
    n=0
    while [ -L "$target" ]; do
        n=$((n + 1))
        if [ "$n" -gt 40 ]; then
            echo "❌ 软链接层数过多，可能存在循环链接：$1" >&2
            return 1
        fi
        link=$(readlink "$target") || return 1
        case $link in
            /*) target=$link ;;
            *) target="$(dirname "$target")/$link" ;;
        esac
    done
    # 规范化 .. 和 .
    dir=$(cd -P "$(dirname "$target")" && pwd) || return 1
    echo "$dir/$(basename "$target")"
}

SELF=$(resolve_self "$0") || exit 1
HERE=$(cd -P "$(dirname "$SELF")" && pwd)

MAIN="$HERE/folder_to_pdf_linux.py"

if [ ! -f "$MAIN" ]; then
    echo "❌ 找不到主程序：$MAIN" >&2
    echo "   请确认 run.sh 与 folder_to_pdf_linux.py 在同一目录。" >&2
    exit 1
fi

# ---------- 找可用的 Python ----------
if command -v python3 >/dev/null 2>&1; then
    PY=python3
elif command -v python >/dev/null 2>&1; then
    PY=python
else
    echo "❌ 找不到 python3。" >&2
    echo "   Debian/Ubuntu：sudo apt install python3" >&2
    echo "   Fedora：       sudo dnf install python3" >&2
    echo "   Arch：         sudo pacman -S python" >&2
    exit 1
fi

# ---------- 版本检查（需要 3.7+） ----------
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 7) else 1)' 2>/dev/null; then
    echo "❌ Python 版本过低：$("$PY" -V 2>&1)，需要 3.7 或更高。" >&2
    exit 1
fi

# 注意：不 cd 到脚本目录。Python 会自动把主程序所在目录加入 sys.path，
# 所以 import pdf_writer 没问题；而保持当前工作目录可以让用户输入的
# 相对路径按预期解析。

exec "$PY" "$MAIN" "$@"
