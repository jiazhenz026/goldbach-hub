#!/usr/bin/env bash
# Build the installer. Usage: packaging/build.sh VERSION   (needs PyInstaller in $VENV and Inno Setup 6)
set -euo pipefail
cd "$(dirname "$0")/.."
VENV="${VENV:?folder of a venv with pyinstaller, pywebview, pystray and pillow}"
W="$(cygpath -m "$(mktemp -d)")"; HUB="$(cygpath -w "$PWD")"
mkdir "$W/hub"; git archive HEAD LICENSE bin config.example.json scripts/install.py skill src web | tar x -C "$W/hub"  # committed files only
"$VENV/Scripts/pyinstaller.exe" --noconfirm --clean --log-level WARN --windowed --onedir --contents-directory lib --name GoldbachHub \
  --icon "$HUB\\web\\icon.ico" --distpath "$W/dist" --workpath "$W/work" --specpath "$W" src/goldbach_hub/app.py
if grep -rlaiE "[\\\\/]Users[\\\\/]+$USERNAME" "$W/dist" "$W/hub"; then echo 'these files contain your user name'; exit 1; fi
printf '\xef\xbb\xbf' > packaging/setup.bom.iss; cat packaging/setup.iss >> packaging/setup.bom.iss
MSYS2_ARG_CONV_EXCL='*' "$LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe" /Qp "/DAppVer=$1" "/DDist=$(cygpath -w "$W/dist/GoldbachHub")" "/DOut=$HUB\\packaging" "/DHub=$(cygpath -w "$W/hub")" 'packaging\setup.bom.iss'
rm -f packaging/setup.bom.iss; rm -rf "$W"
ls -la packaging/*.exe
