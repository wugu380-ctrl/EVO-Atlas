"""Build local Windows artifacts. No driver, network, game access or installation."""
import argparse
import hashlib
import importlib.metadata
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "client"
TINY = "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def installer(app, out):
    framework = Path(os.environ["WINDIR"]) / "Microsoft.NET"
    compilers = (framework / arch / "v4.0.30319" / "csc.exe"
                 for arch in ("Framework64", "Framework"))
    csc = next((p for p in compilers if p.is_file()), None)
    if csc is None:
        raise SystemExit("安装器需要 .NET Framework 4.x 的 csc.exe")
    base = ROOT / "installer"
    with tempfile.TemporaryDirectory(dir=out, prefix="setup-") as stage:
        work = Path(stage)
        payload = work / "program.exe"
        shutil.copyfile(app, payload)
        (work / "hash.txt").write_text(digest(payload).upper(), encoding="ascii")
        target = work / "AtlasSetup.exe"
        files = ["/win32manifest:" + str(base / "Atlas.manifest"),
                 "/resource:program.exe,Atlas.Payload,private",
                 "/resource:hash.txt,Atlas.Hash,private", "/out:" + str(target),
                 str(base / "Setup.cs")]
        refs = ["/reference:" + name + ".dll" for name in
                ("System", "System.Core", "System.Drawing", "System.Windows.Forms", "Microsoft.CSharp")]
        subprocess.run([csc, "/nologo", "/noconfig", "/optimize+", "/platform:anycpu",
                        "/target:winexe", "/codepage:65001", *refs, *files],
                       cwd=work, check=True, env=dict(os.environ, TEMP=stage, TMP=stage))
        # --verify reads the embedded hash only. No wizard, installation or app launch.
        subprocess.run([target, "--verify"], check=True, cwd=work)
        target.replace(out / target.name)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--installer", action="store_true", help="同时生成不含驱动的安装器")
    cli.add_argument("--model", type=Path, help="本机单独取得的 YOLOX-Tiny 0.1.1rc0 ONNX")
    args = cli.parse_args()
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("请在 Windows x64 环境中构建")
    if importlib.metadata.version("windows-capture") != "2.0.1":
        raise SystemExit("请安装 windows-capture 2.0.1")
    data = [ROOT / "THIRD_PARTY.md", SRC / "risk_model.json"]
    if args.model:
        model = args.model.resolve(strict=True)
        if model.name != "yolox_tiny.onnx" or digest(model) != TINY:
            raise SystemExit("YOLOX-Tiny 文件名或摘要不匹配")
        data.extend([model, ROOT / "notices" / "LICENSE-YOLOX.txt",
                     ROOT / "notices" / "YOLOX-MODEL.txt"])
    for entry in data:
        if not entry.is_file():
            raise SystemExit("缺少构建输入 " + entry.name)
    out = ROOT / "dist"
    scratch = ROOT / "build"
    out.mkdir(exist_ok=True)
    scratch.mkdir(exist_ok=True)
    options = ["--noconfirm", "--onefile", "--windowed", "--noupx", "--icon", "NONE",
               "--name", "AtlasResearch", "--distpath", str(out), "--specpath", str(scratch),
               "--workpath", str(scratch), "--hidden-import", "windows_capture.windows_capture",
               "--hidden-import", "risk_model"]
    for name in ("matplotlib", "IPython", "pytest", "cv2.typing"):
        options.extend(["--exclude-module", name])
    for path in data:
        options.extend(["--add-data", f"{path}:."])
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(scratch / "cache"),
               PYTHONDONTWRITEBYTECODE="1", TEMP=str(scratch), TMP=str(scratch))
    subprocess.run([sys.executable, "-B", "-m", "PyInstaller", *options, SRC / "copilot.py"],
                   env=env, cwd=ROOT, check=True)
    app = out / "AtlasResearch.exe"
    if args.installer:
        installer(app, out)
    for name in ([app, out / "AtlasSetup.exe"] if args.installer else [app]):
        print(name.name, digest(name))


if __name__ == "__main__":
    main()
