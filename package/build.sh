#!/usr/bin/env bash
# Build the installer. Usage: package/build.sh VERSION   (needs PyInstaller in $VENV and Inno Setup 6)
set -euo pipefail
cd "$(dirname "$0")/.."
VENV="${VENV:?folder of a venv with pyinstaller, pywebview, pystray and pillow}"
W="$(cygpath -m "$(mktemp -d)")"; HUB="$(cygpath -w "$PWD")"
"$VENV/Scripts/pyinstaller.exe" --noconfirm --clean --log-level WARN --windowed --onedir --contents-directory lib --name GoldbachHub \
  --icon "$HUB\\web\\icon.ico" --distpath "$W/dist" --workpath "$W/work" --specpath "$W" app.py
printf '\xef\xbb\xbf' > package/setup.bom.iss; cat package/setup.iss >> package/setup.bom.iss
MSYS2_ARG_CONV_EXCL='*' "$LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe" /Qp "/DAppVer=$1" "/DDist=$(cygpath -w "$W/dist/GoldbachHub")" "/DOut=$HUB\\package" "/DHub=$HUB" 'package\setup.bom.iss'
rm -f package/setup.bom.iss; rm -rf "$W"
ls -la package/*.exe
