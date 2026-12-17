# PyInstaller の設定（Windowsで python -m PyInstaller packaging/shin-tokumei.spec）。
# onedir で dist/ShinTokumei/ を作る。OCRのモデルは実行ファイルの隣の models/onnx に置く
# （core/ocr_engine.py の default_models_dir と同じ場所）。先に scripts/fetch_models.py でモデルを用意する。
import shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from shin_tokumei.core.ocr_engine import check_models  # noqa: E402

MODELS = ROOT / "models" / "onnx"
check_models(MODELS)  # 版とハッシュが合わなければ止める

NAME = "ShinTokumei"

datas = []
datas += collect_data_files("sudachipy")
datas += collect_data_files("sudachidict_core")
binaries = collect_dynamic_libs("onnxruntime")

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=["shin_tokumei.selfcheck"],
    excludes=["tkinter", "matplotlib", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,  # 画面のアプリ（黒い窓を出さない）
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)

# モデルとライセンスを実行ファイルの隣に置く
out = Path(DISTPATH) / NAME
shutil.copytree(MODELS, out / "models" / "onnx", dirs_exist_ok=True)
check_models(out / "models" / "onnx")
shutil.copy2(ROOT / "LICENSE", out / "LICENSE.txt")
shutil.copy2(ROOT / "packaging" / "README.txt", out / "README.txt")
