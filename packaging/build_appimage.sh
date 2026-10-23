#!/usr/bin/env bash
# Build dist/Verus_Electrum_Wallet-<version>-x86_64.AppImage.
#
# Freezes the wallet with PyInstaller, lays out an AppDir and packs it with appimagetool.
# Needs the project venv (.venv) and internet access the first time, to fetch appimagetool and the
# AppImage runtime into build/tools.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
BUILD="$ROOT/build"
TOOLS="$BUILD/tools"
APPDIR="$BUILD/AppDir"
NAME=verus-electrum-wallet
VERSION="$("$PY" -c 'import sys; sys.path.insert(0, "'"$ROOT"'"); import verus_wallet; print(verus_wallet.__version__)')"
OUT="$ROOT/dist/Verus_Electrum_Wallet-$VERSION-x86_64.AppImage"

mkdir -p "$TOOLS" "$ROOT/dist"

# ---------------------------------------------------------------- tools
"$PY" -m PyInstaller --version >/dev/null 2>&1 || uv pip install --python "$PY" pyinstaller
fetch() {
    [ -s "$TOOLS/$1" ] || curl -fL --retry 3 -o "$TOOLS/$1" "$2"
    chmod +x "$TOOLS/$1"
}
fetch appimagetool https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
fetch runtime-x86_64 https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64

# ---------------------------------------------------------------- freeze
# Only the Qt modules the wallet uses; the rest of PySide6 would add a few hundred MB.
EXCLUDES=()
for m in QtNetwork QtQml QtQuick QtQuick3D QtQuickWidgets QtWebEngineCore QtWebEngineWidgets QtWebChannel \
         QtWebSockets QtMultimedia QtMultimediaWidgets QtPdf QtPdfWidgets QtCharts QtDataVisualization \
         QtGraphs QtSql QtTest QtDesigner QtBluetooth QtPositioning QtLocation QtSensors QtSerialPort \
         QtRemoteObjects QtScxml QtTextToSpeech Qt3DCore Qt3DRender QtOpenGL QtOpenGLWidgets QtHelp \
         QtSpatialAudio QtHttpServer QtNfc QtUiTools QtXml QtConcurrent QtDBus QtStateMachine; do
    EXCLUDES+=(--exclude-module "PySide6.$m")
done

rm -rf "$BUILD/pyinstaller" "$APPDIR"
"$PY" -m PyInstaller --noconfirm --clean --windowed --name "$NAME" \
    --distpath "$BUILD/pyinstaller/dist" --workpath "$BUILD/pyinstaller/work" --specpath "$BUILD/pyinstaller" \
    --paths "$ROOT" \
    --add-data "$ROOT/verus_wallet/gui/assets:verus_wallet/gui/assets" \
    --collect-all coincurve --hidden-import _cffi_backend --collect-data mnemonic \
    --exclude-module tkinter --exclude-module pytest "${EXCLUDES[@]}" \
    "$ROOT/packaging/launcher.py"

# ---------------------------------------------------------------- AppDir
mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$BUILD/pyinstaller/dist/$NAME" "$APPDIR/usr/lib/$NAME"
install -m 755 "$ROOT/packaging/AppRun" "$APPDIR/AppRun"
cp "$ROOT/packaging/$NAME.desktop" "$APPDIR/$NAME.desktop"
cp "$ROOT/packaging/$NAME.desktop" "$APPDIR/usr/share/applications/"

# Render the Verus app icon (SVG) to the 256 px PNG that AppImage desktop integration expects.
QT_QPA_PLATFORM=offscreen "$PY" - "$ROOT/verus_wallet/gui/assets/verus-app-icon.svg" "$APPDIR/$NAME.png" <<'EOF'
import sys
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
app = QGuiApplication([])
img = QImage(256, 256, QImage.Format_ARGB32)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
QSvgRenderer(QByteArray(open(sys.argv[1], "rb").read())).render(p, QRectF(0, 0, 256, 256))
p.end()
assert img.save(sys.argv[2])
EOF
cp "$APPDIR/$NAME.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/$NAME.png"
ln -sf "$NAME.png" "$APPDIR/.DirIcon"

# ---------------------------------------------------------------- pack
# APPIMAGE_EXTRACT_AND_RUN lets appimagetool run without FUSE.
rm -f "$OUT"
APPIMAGE_EXTRACT_AND_RUN=1 ARCH=x86_64 "$TOOLS/appimagetool" --no-appstream \
    --runtime-file "$TOOLS/runtime-x86_64" "$APPDIR" "$OUT"
echo "Built $OUT ($(du -h "$OUT" | cut -f1))"
