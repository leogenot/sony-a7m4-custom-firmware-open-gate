"""Opens the picker page in a pywebview window and answers its calls with a7m4.card.CardPicker.

The page calls Bridge methods, which map one to one onto CardPicker and return the whole page state as JSON. The page
never sees a file path except the card's own folder, and only this file knows what the picker bundles.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import shutil
import sys
import threading

from a7m4.card import MAX_MODULE_BYTES, CardError, CardPicker, CardView, ReleaseAsset, ReleaseAssets
from a7m4.module_meta import MetaError, ModuleMetadata, read_meta

TITLE = "A7 IV card features"


def bundle_dir() -> Path:
    """The picker folder: next to this file in a checkout, or PyInstaller's unpacked bundle."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "picker"


@dataclass(frozen=True)
class Bundle:
    """What ships with the picker: module files to add, loader updates to stage, and the planned-feature catalog."""
    modules: dict[str, tuple[Path, ModuleMetadata]]
    releases: ReleaseAssets
    catalog: list[dict]


def load_bundle(folder: Path, modules: Path | None = None, releases: Path | None = None) -> Bundle:
    return Bundle(
        modules=_bundled_modules(modules or folder / "modules"),
        releases=_bundled_releases(releases or folder / "releases"),
        catalog=json.loads((folder / "catalog.json").read_text(encoding="utf-8"))["features"],
    )


def _bundled_modules(folder: Path) -> dict[str, tuple[Path, ModuleMetadata]]:
    found = {}
    for path in sorted(folder.glob("*.so")) if folder.is_dir() else ():
        if path.stat().st_size > MAX_MODULE_BYTES:
            continue
        try:
            meta = read_meta(path.read_bytes())
        except MetaError:
            continue
        if path.name == f"{meta.id}.so":
            found[meta.id] = (path, meta)
    return found


def _bundled_releases(folder: Path) -> ReleaseAssets:
    """Each <folder>/<name>/ holds BODYDATA.DAT and release.txt (version, sha256, abi, loader_revision)."""
    loaders = {}
    for release in sorted(folder.iterdir()) if folder.is_dir() else ():
        info, dat = release / "release.txt", release / "BODYDATA.DAT"
        if not (info.is_file() and dat.is_file()):
            continue
        fields = dict(line.split("=", 1) for line in info.read_text(encoding="ascii").splitlines() if "=" in line)
        loaders[release.name] = ReleaseAsset(dat, fields["version"], fields["sha256"], int(fields["abi"]),
                                             int(fields["loader_revision"]))
    return ReleaseAssets(loaders)


class Bridge:
    """The page's API (window.pywebview.api). Other attributes stay private: pywebview exposes every public one.

    Every call returns the page state: {"ok", "card", "bundled", "releases", "catalog"}, plus "error" when refused.
    choose_card also says whether a folder was chosen: two cards in one reader mount at the same path.
    """

    def __init__(self, bundle: Bundle) -> None:
        self._bundle = bundle
        self._picker: CardPicker | None = None
        self._window = None
        self._lock = threading.Lock()   # pywebview runs each call on its own thread

    def state(self) -> dict:
        with self._lock:
            return self._reply()

    def choose_card(self) -> dict:
        import webview

        start = "/Volumes" if sys.platform == "darwin" else ""
        chosen = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start)
        with self._lock:
            if not chosen:
                return {**self._reply(), "chosen": False}
            try:
                self._open(Path(chosen[0]))
            except CardError as error:
                return {**self._reply(error), "chosen": True}
            return {**self._reply(), "chosen": True}

    def prepare(self) -> dict:
        return self._run(lambda picker: picker.prepare())

    def add_module(self, module: str, enabled: bool) -> dict:
        def add(picker: CardPicker) -> None:
            if module not in self._bundle.modules:
                raise CardError("UNKNOWN_MODULE", f"This picker doesn't bundle {module!r}.")
            picker.add_module(self._bundle.modules[module][0], bool(enabled))
        return self._run(add)

    def set_enabled(self, module: str, enabled: bool) -> dict:
        return self._run(lambda picker: picker.set_enabled(str(module), bool(enabled)))

    def save_options(self, module: str, values: dict) -> dict:
        def save(picker: CardPicker) -> None:
            if not isinstance(values, dict):
                raise CardError("INVALID_OPTION", "Options must be a key and value list.")
            picker.save_options(str(module), {str(key): value for key, value in values.items()})
        return self._run(save)

    def retry(self, module: str) -> dict:
        return self._run(lambda picker: picker.retry(str(module)))

    def stage_loader(self, release: str, replace: bool = False) -> dict:
        return self._run(lambda picker: picker.stage_loader(str(release), bool(replace)))

    def _attach(self, window) -> None:
        self._window = window

    def _open(self, card: Path) -> None:
        self._picker = CardPicker(card, self._bundle.releases)

    def _run(self, action: Callable[[CardPicker], object]) -> dict:
        with self._lock:
            try:
                if self._picker is None:
                    raise CardError("NO_CARD", "Choose a card first.")
                action(self._picker)
            except CardError as error:
                return self._reply(error)
            except OSError as error:
                return self._reply(CardError("CARD_IO", f"The card couldn't be read or written: {error.strerror}",
                                             "Check the card is still in the reader."))
            return self._reply()

    def _reply(self, error: CardError | None = None) -> dict:
        card = None
        if self._picker is not None:
            try:
                view = self._picker.inspect()
            except (CardError, OSError):
                self._picker = None     # removed or replaced: the page asks for a card again
            else:
                card = {**_view_json(view), "size": _size_label(view.root)}
        reply = {"ok": error is None, "card": card, "releases": _by_version(self._bundle.releases.loaders),
                 "bundled": [asdict(meta) for _, meta in self._bundle.modules.values()],
                 "catalog": self._bundle.catalog}
        if error is not None:
            reply["error"] = {"code": error.code, "message": str(error), "hint": error.hint}
        return reply


def _by_version(names) -> list[str]:
    """Release names oldest first, comparing numbers as numbers (0.9 before 0.10)."""
    return sorted(names, key=lambda name: [(0, int(part), "") if part.isdigit() else (1, 0, part)
                                           for part in re.split(r"(\d+)", name)])


def _view_json(view: CardView) -> dict:
    data = asdict(view)
    data["root"] = str(view.root)
    data["modules"] = [{**asdict(module), "options": dict(module.options)} for module in view.modules]
    return data


def _size_label(root: Path) -> str:
    try:
        total = shutil.disk_usage(root).total
    except OSError:
        return ""
    return f"{total / 1e9:.0f} GB" if total >= 1e9 else f"{total / 1e6:.0f} MB"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="a7iv-card-features", description=TITLE)
    parser.add_argument("--card", type=Path, help="open this card folder at start")
    parser.add_argument("--modules", type=Path, help="module files to offer, instead of the bundled ones")
    parser.add_argument("--releases", type=Path, help="loader updates to offer, instead of the bundled ones")
    parser.add_argument("--debug", action="store_true", help="open the web inspector")
    args = parser.parse_args(argv)

    import webview

    folder = bundle_dir()
    bridge = Bridge(load_bundle(folder, args.modules, args.releases))
    if args.card:
        bridge._open(args.card)
    window = webview.create_window(TITLE, url=str(folder / "web" / "index.html"), js_api=bridge,
                                   width=620, height=760, min_size=(480, 520))
    bridge._attach(window)
    webview.start(debug=args.debug)


if __name__ == "__main__":
    main()
