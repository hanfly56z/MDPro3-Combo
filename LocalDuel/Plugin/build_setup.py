"""Bundle the compiled plugin, reviewed BepInEx distribution, and exact interop cache."""

import argparse
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent

NOTICES = """MDPro3 Combo

BepInEx 6.0.0-be.793 is distributed under the LGPL-2.1 license.
Source: https://github.com/BepInEx/BepInEx/tree/dbc82f05b8ea34833de5b6a723eb60dd8398e0b1
Distribution: https://builds.bepinex.dev/projects/bepinex_be/793

Harmony, UnityDoorstop, Il2CppInterop, Cpp2IL, Mono.Cecil, MonoMod and
Microsoft .NET are distributed with BepInEx under their respective licenses.
They have not been modified by this installer.

The interop files were generated locally for the supported MDPro3 Windows x64
build. The game, its original resources and the user's decks are separate
from this installer.
"""


def add_tree(archive, base, name):
    root = base / name
    for file in sorted(root.rglob("*")):
        if file.is_file():
            archive.write(file, file.relative_to(base).as_posix())


def build(loader, reference_game, plugin, license_file, output):
    cfg = (reference_game / "BepInEx/config/BepInEx.cfg").read_text(encoding="utf-8-sig")
    cfg, replacements = re.subn(r"(\[Logging\.Console\][^\[]*?^Enabled = )true", r"\g<1>false",
                                cfg, count=1, flags=re.M)
    if replacements != 1:
        raise RuntimeError("Cannot locate the BepInEx console setting.")
    if not (reference_game / "BepInEx/interop/assembly-hash.txt").is_file():
        raise FileNotFoundError("The exact MDPro3 interop cache must be generated before packaging.")
    with tempfile.TemporaryDirectory(prefix="mdpro3-combo-build-") as directory:
        payload = Path(directory) / "payload.zip"
        with ZipFile(payload, "w", ZIP_DEFLATED, compresslevel=6) as archive:
            for name in ("winhttp.dll", ".doorstop_version", "doorstop_config.ini"):
                archive.write(loader / name, name)
            for folder in ("BepInEx/core", "dotnet"):
                add_tree(archive, loader, folder)
            for folder in ("BepInEx/interop", "BepInEx/unity-libs"):
                add_tree(archive, reference_game, folder)
            archive.writestr("BepInEx/config/BepInEx.cfg", cfg)
            archive.writestr("Expansions/.mdpro3-combo", b"")
            archive.writestr("BepInEx/plugins/MDPro3Combo/NOTICE.txt", NOTICES)
            archive.write(license_file, "BepInEx/plugins/MDPro3Combo/BepInEx-LICENSE.txt")
            archive.write(plugin, "BepInEx/plugins/MDPro3Combo/MDPro3.Combo.dll")
            for name in ("combo_bridge.py", "match.py", "launcher.py", "native_host.py"):
                archive.write(HERE.parent / name, f"BepInEx/plugins/MDPro3Combo/Runtime/{name}")
        framework = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319")
        subprocess.run([
            str(framework / "csc.exe"), "/nologo", "/target:winexe", "/optimize+",
            "/r:System.IO.Compression.dll", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
            f"/resource:{payload},payload.zip", f"/out:{output}", str(HERE / "Setup.cs"),
        ], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("loader", "reference-game", "plugin", "license-file", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    build(args.loader, args.reference_game, args.plugin, args.license_file, args.output)
