"""Builds the picker for the OS it runs on, unsigned: dist/A7IV-Card-Features.dmg on macOS, .exe on Windows.

Run from a checkout with the picker-build extra installed: python picker/build.py. CI runs the same script
(.github/workflows/picker.yml).
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

NAME = "A7IV-Card-Features"
BUNDLE_ID = "io.github.a7m4-open-gate.card-features"
REPO = Path(__file__).resolve().parent.parent
PICKER = REPO / "picker"


def pyinstaller(dist: Path, work: Path) -> None:
    args = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", NAME,
            "--paths", str(REPO), "--distpath", str(dist), "--workpath", str(work), "--specpath", str(work),
            "--add-data", f"{PICKER / 'web'}:picker/web", "--add-data", f"{PICKER / 'catalog.json'}:picker"]
    for optional in ("modules", "releases"):    # bundled module files and loader updates, once there are any
        if (PICKER / optional).is_dir():
            args += ["--add-data", f"{PICKER / optional}:picker/{optional}"]
    if sys.platform == "darwin":
        args += ["--onedir", "--osx-bundle-identifier", BUNDLE_ID]   # a .app bundle can't be onefile
    else:
        args += ["--onefile"]
    subprocess.run([*args, str(PICKER / "launch.py")], check=True)


def dmg(dist: Path) -> Path:
    """A compressed disk image holding the app and an Applications shortcut to drag it onto."""
    image = dist / f"{NAME}.dmg"
    with tempfile.TemporaryDirectory() as staging:
        shutil.copytree(dist / f"{NAME}.app", Path(staging) / f"{NAME}.app", symlinks=True)
        (Path(staging) / "Applications").symlink_to("/Applications")
        subprocess.run(["hdiutil", "create", "-volname", NAME, "-srcfolder", staging, "-ov", "-format", "UDZO",
                        str(image)], check=True)
    return image


def main() -> None:
    dist, work = REPO / "dist", REPO / "build" / "picker"
    pyinstaller(dist, work)
    output = dmg(dist) if sys.platform == "darwin" else dist / f"{NAME}.exe"
    print(f"built {output}")


if __name__ == "__main__":
    main()
