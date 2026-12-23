"""The module card as the desktop picker sees it (docs/card-layout.md).

The only Python code that knows the card tree. The picker's page and app shell call CardPicker and render the
CardView it returns; they never touch card paths. Nothing here talks to the camera.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import secrets
from typing import Literal

from .common import ToolError, sha256
from .module_meta import _ID, _KEY, _VALUE, MetaError, ModuleMetadata, read_meta

ModuleId = str
OptionValue = str                   # config.txt values are text; the module's OptionSpec gives them meaning

Compatibility = Literal["compatible", "incompatible", "unknown"]
Quarantine = Literal["none", "tripped", "retry-pending"]


@dataclass(frozen=True)
class LoaderObservation:
    """pilot/loader.txt: the loader that ran on the last boot with this card, not proof of what is flashed now."""
    model: str
    firmware: str
    abi: int
    loader_revision: int
    api_size: int
    features: int
    version: str
    drive: str


@dataclass(frozen=True)
class StagedUpdate:
    """pilot/update.txt, describing the BODYDATA.DAT in the card root."""
    version: str
    sha256: str
    abi: int
    loader_revision: int


@dataclass(frozen=True)
class ModuleView:
    id: ModuleId
    enabled: bool                       # pilot/<id>.so rather than pilot/off/<id>.so
    metadata: ModuleMetadata | None     # None when the file has no valid .pilot.meta
    options: Mapping[str, OptionValue]  # config.txt merged over the schema's defaults
    compatibility: Compatibility        # against `loader`; "unknown" without loader.txt
    quarantine: Quarantine              # from state/<id>/fuse.log and state/<id>/retry
    problem: str | None                 # why it can't be turned on, if it can't
    last_result: str | None             # the last "result=" line of modules/<id>/module.log


@dataclass(frozen=True)
class CardView:
    root: Path
    modules: tuple[ModuleView, ...]     # ASCII id order, as the loader loads them
    loader: LoaderObservation | None
    staged_update: StagedUpdate | None
    disabled: bool                      # pilot/disable present


@dataclass(frozen=True)
class ReleaseAsset:
    """A loader update shipped with the picker, with the evidence it was built with."""
    path: Path
    version: str
    sha256: str
    abi: int
    loader_revision: int


@dataclass(frozen=True)
class ReleaseAssets:
    loaders: Mapping[str, ReleaseAsset]  # release name -> asset


class CardError(ToolError):
    """A card operation was refused; `code` says why (e.g. INCOMPATIBLE, INVALID_OPTION, CARD_CHANGED)."""


# Loader limits and file rules from docs/card-layout.md.
MAX_MODULES = 16
MAX_MODULE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
MAX_CONFIG_BYTES = 1024
_TOKEN = re.compile(r"[0-9a-f]{16}")
_RECORD_VALUE = re.compile(r"[\x21-\x7e]{1,127}")  # loader.txt/update.txt: a sha256 or version needs more than _VALUE
_FUSE = re.compile(r"PILOT_FUSE state=(ARMED|COMPLETE|TRIPPED|RETRY) retry=(-|[0-9a-f]{16}) so=[0-9a-f]{16}")
_TAIL_BYTES = 16 * 1024     # how much of a log the picker reads: its end, where the latest record is
_RESULT_CHARS = 200


class CardPicker:
    """One selected card. Every method re-checks the card is still the one selected, and returns the fresh view."""

    def __init__(self, root: Path, releases: ReleaseAssets) -> None:
        self.root = Path(root)
        self.releases = releases
        self._identity = self._stat_root()

    def inspect(self) -> CardView:
        self._check_card()
        pilot = self._pilot
        loader = _loader(_read_kv(pilot / "loader.txt", _RECORD_VALUE))
        found: dict[str, list[tuple[bool, Path]]] = {}
        for enabled, folder in ((True, pilot), (False, pilot / "off")):
            for path in _module_files(folder):
                found.setdefault(path.stem.lower(), []).append((enabled, path))
        modules = tuple(self._module(module_id, copies, loader) for module_id, copies in sorted(found.items()))
        return CardView(
            root=self.root, modules=modules, loader=loader,
            staged_update=_staged(_read_kv(pilot / "update.txt", _RECORD_VALUE)),
            disabled=(pilot / "disable").exists(),
        )

    def prepare(self) -> CardView:
        """Makes the card a module card: creates pilot/ and pilot/off/. The loader never creates pilot/ itself."""
        self._check_card()
        (self._pilot / "off").mkdir(parents=True, exist_ok=True)
        return self.inspect()

    def add_module(self, source: Path, enabled: bool) -> CardView:
        """Copies a module file to pilot/<id>.so (on) or pilot/off/<id>.so (off), replacing that module's file.

        Refuses a file without valid metadata, one whose name isn't <id>.so, and one known not to match the loader
        that last ran with this card.
        """
        self._check_card()
        self._require_prepared()
        source = Path(source)
        data = _read_at_most(source, MAX_MODULE_BYTES)
        if data is None:
            raise CardError("MODULE_TOO_BIG", f"{source.name} is larger than the loader's 2 MiB limit.")
        try:
            meta = read_meta(data)
        except MetaError as error:
            raise CardError("BAD_MODULE", f"{source.name} isn't a card module: {error}") from None
        if source.name.lower() != f"{meta.id}.so":
            raise CardError("BAD_MODULE", f"{source.name} says it is {meta.id}; its file must be {meta.id}.so.")
        view = self.inspect()
        if _compatibility(meta, view.loader) == "incompatible":
            raise CardError("INCOMPATIBLE", f"{meta.name} doesn't match the loader on this card.",
                            "Put the loader update on the card and update the camera first.")
        if enabled:
            self._require_room(meta.id, len(data))
        target = (self._pilot if enabled else self._pilot / "off") / f"{meta.id}.so"
        _write_verified(target, data)
        for path in self._module_paths(meta.id):
            if path.parent != target.parent:    # same folder: FAT names are case-insensitive, so it is the target
                path.unlink()
        return self.inspect()

    def set_enabled(self, module: ModuleId, enabled: bool) -> CardView:
        """Moves pilot/<id>.so to or from pilot/off/; refuses to turn on a known-incompatible or broken module."""
        self._check_card()
        view = self.inspect()
        current = _require_module(view, module)
        if current.enabled == enabled:
            return view
        if enabled:
            if current.problem:
                raise CardError("BROKEN", f"{module} can't be turned on: {current.problem}")
            if current.compatibility == "incompatible":
                raise CardError("INCOMPATIBLE", f"{module} doesn't match the loader on this card.",
                                "Put the loader update on the card and update the camera first.")
        paths = self._module_paths(module)
        if len(paths) != 1:
            raise CardError("DUPLICATE", f"{module} is in both pilot/ and pilot/off/.", "Remove one copy first.")
        source = paths[0]
        if enabled:
            self._require_room(module, source.stat().st_size)
        target = (self._pilot if enabled else self._pilot / "off") / f"{module}.so"
        target.parent.mkdir(exist_ok=True)
        source.rename(target)
        return self.inspect()

    def save_options(self, module: ModuleId, values: Mapping[str, OptionValue]) -> CardView:
        """Validates against the module's schema, then writes modules/<id>/config.txt (temp file, replace, read back)."""
        self._check_card()
        current = _require_module(self.inspect(), module)
        if current.metadata is None:
            raise CardError("BROKEN", f"{module} has no valid metadata, so it has no options to save.")
        specs = {spec.key: spec for spec in current.metadata.options}
        for key, value in values.items():
            if key not in specs:
                raise CardError("INVALID_OPTION", f"{module} has no option {key!r}.")
            if not specs[key].accepts(value):
                raise CardError("INVALID_OPTION", f"{value!r} isn't a valid value for {specs[key].title}.")
        if not specs:
            return self.inspect()
        merged = {**current.options, **values}
        text = "".join(f"{key}={merged[key]}\n" for key in specs).encode("ascii")
        if len(text) > MAX_CONFIG_BYTES:
            raise CardError("INVALID_OPTION", f"{module}'s options don't fit in config.txt's 1 KiB.")
        folder = self._pilot / "modules" / module
        folder.mkdir(parents=True, exist_ok=True)
        _write_verified(folder / "config.txt", text)
        return self.inspect()

    def retry(self, module: ModuleId) -> CardView:
        """Writes a fresh token to state/<id>/retry so the loader tries a quarantined module once more."""
        self._check_card()
        _require_module(self.inspect(), module)
        folder = self._pilot / "state" / module
        folder.mkdir(parents=True, exist_ok=True)
        _write_verified(folder / "retry", secrets.token_hex(8).encode("ascii"))
        return self.inspect()

    def stage_loader(self, release: str, replace: bool = False) -> CardView:
        """Copies the release's verified BODYDATA.DAT to the card root and writes pilot/update.txt.

        A different existing BODYDATA.DAT is replaced only with replace=True.
        """
        self._check_card()
        self._require_prepared()
        asset = self.releases.loaders.get(release)
        if asset is None:
            raise CardError("UNKNOWN_RELEASE", f"This picker has no loader release {release!r}.")
        data = asset.path.read_bytes()
        if hashlib.sha256(data).hexdigest() != asset.sha256:
            raise CardError("BAD_RELEASE", f"The bundled loader {release} doesn't match its recorded sha256.",
                            "Download the picker again.")
        target = self.root / "BODYDATA.DAT"
        same = target.exists() and sha256(target) == asset.sha256
        if target.exists() and not same and not replace:
            raise CardError("UPDATE_EXISTS", "The card already holds a different BODYDATA.DAT.",
                            "Confirm to replace it.")
        if not same:
            _write_verified(target, data)
        update = (f"version={asset.version}\nsha256={asset.sha256}\nabi={asset.abi}\n"
                  f"loader_revision={asset.loader_revision}\n")
        _write_verified(self._pilot / "update.txt", update.encode("ascii"))
        return self.inspect()

    @property
    def _pilot(self) -> Path:
        return self.root / "pilot"

    def _stat_root(self) -> tuple[int, int]:
        try:
            stat = self.root.stat()
        except OSError:
            raise CardError("NO_CARD", f"{self.root} can't be read.", "Choose the card again.") from None
        if not self.root.is_dir():
            raise CardError("NO_CARD", f"{self.root} isn't a folder.")
        return stat.st_dev, stat.st_ino

    def _check_card(self) -> None:
        try:
            same = self._stat_root() == self._identity
        except CardError:
            same = False
        if not same:
            raise CardError("CARD_CHANGED", "The selected card was removed or replaced.", "Choose the card again.")

    def _require_prepared(self) -> None:
        if not self._pilot.is_dir():
            raise CardError("NOT_PREPARED", "This card has no pilot folder yet.", "Prepare the card first.")

    def _require_room(self, module: ModuleId, size: int) -> None:
        """Refuses to put a module of size bytes in pilot/ when the loader would skip one for its count or total limit.

        The other files count as the loader counts them: names that aren't module ids take no slot, and a file over
        the 2 MiB limit takes a slot but adds nothing to the 8 MiB total.
        """
        others = [path.stat().st_size for path in _module_files(self._pilot)
                  if _ID.fullmatch(path.stem.lower()) and path.stem.lower() != module]
        if len(others) >= MAX_MODULES:
            raise CardError("TOO_MANY", f"The loader loads at most {MAX_MODULES} modules.", "Turn one off first.")
        if size + sum(other for other in others if other <= MAX_MODULE_BYTES) > MAX_TOTAL_BYTES:
            raise CardError("TOO_BIG_IN_TOTAL", "The loader loads at most 8 MiB of modules in total.",
                            "Turn one off first.")

    def _module_paths(self, module: ModuleId) -> list[Path]:
        return [path for folder in (self._pilot, self._pilot / "off") for path in _module_files(folder)
                if path.stem.lower() == module]

    def _module(self, module_id: str, copies: list[tuple[bool, Path]],
                loader: LoaderObservation | None) -> ModuleView:
        enabled, path = copies[0]       # the pilot/ copy when there are two: the one the loader loads
        metadata, problem = None, None
        if not _ID.fullmatch(module_id):
            problem = "its file name isn't a valid module id"
        elif path.stat().st_size > MAX_MODULE_BYTES:
            problem = "it is larger than the loader's 2 MiB limit"
        else:
            try:
                metadata = read_meta(path.read_bytes())
            except MetaError as error:
                problem = f"its metadata is unreadable: {error}"
            else:
                if metadata.id != module_id:
                    problem = f"its metadata says it is {metadata.id}"
        if len(copies) > 1:
            problem = "it is in both pilot/ and pilot/off/; remove one copy"
        module_dir = self._pilot / "modules" / module_id
        state_dir = self._pilot / "state" / module_id
        return ModuleView(
            id=module_id, enabled=enabled, metadata=metadata,
            options=_options(metadata, module_dir / "config.txt"),
            compatibility=_compatibility(metadata, loader) if metadata else "unknown",
            quarantine=_quarantine(state_dir), problem=problem,
            last_result=_last_result(module_dir / "module.log"),
        )


def _module_files(folder: Path) -> list[Path]:
    """<id>.so regular files in one folder; dot-files such as macOS ._x.so and every other name are ignored."""
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    return sorted(path for path in entries
                  if path.suffix.lower() == ".so" and not path.name.startswith(".") and path.is_file())


def _find(view: CardView, module: ModuleId) -> ModuleView | None:
    return next((item for item in view.modules if item.id == module), None)


def _require_module(view: CardView, module: ModuleId) -> ModuleView:
    found = _find(view, module)
    if found is None:
        raise CardError("UNKNOWN_MODULE", f"The card has no module {module!r}.")
    return found


def _compatibility(meta: ModuleMetadata, loader: LoaderObservation | None) -> Compatibility:
    if loader is None:
        return "unknown"
    matches = (meta.abi == loader.abi and loader.loader_revision >= meta.min_loader
               and loader.api_size >= meta.min_api_size and meta.needs & ~loader.features == 0
               and meta.firmware == loader.firmware)
    return "compatible" if matches else "incompatible"


def _read_at_most(path: Path, limit: int) -> bytes | None:
    """The file's bytes, or None when it is larger than limit. Card files are untrusted, so reads are bounded."""
    with open(path, "rb") as stream:
        data = stream.read(limit + 1)
    return data if len(data) <= limit else None


def _read_kv(path: Path, value_rule: re.Pattern[str] = _VALUE) -> dict[str, str] | None:
    """A config.txt-form file (key=value lines, ASCII, at most 1 KiB); None when missing or invalid."""
    try:
        data = _read_at_most(path, MAX_CONFIG_BYTES)
    except OSError:
        return None
    if data is None or not data.isascii():
        return None
    values: dict[str, str] = {}
    for line in data.decode("ascii").replace("\r\n", "\n").split("\n"):
        if not line:
            continue
        key, sep, value = line.partition("=")
        if not sep or not _KEY.fullmatch(key) or not value_rule.fullmatch(value) or key in values:
            return None
        values[key] = value
    return values


def _loader(fields: dict[str, str] | None) -> LoaderObservation | None:
    try:
        return LoaderObservation(
            model=fields["model"], firmware=fields["firmware"], abi=int(fields["abi"]),
            loader_revision=int(fields["loader_revision"]), api_size=int(fields["api_size"]),
            features=int(fields["features"], 16), version=fields["version"], drive=fields["drive"],
        )
    except (TypeError, KeyError, ValueError):
        return None


def _staged(fields: dict[str, str] | None) -> StagedUpdate | None:
    try:
        return StagedUpdate(version=fields["version"], sha256=fields["sha256"], abi=int(fields["abi"]),
                            loader_revision=int(fields["loader_revision"]))
    except (TypeError, KeyError, ValueError):
        return None


def _options(metadata: ModuleMetadata | None, config: Path) -> dict[str, OptionValue]:
    """config.txt over the schema's defaults. An invalid file makes the module apply nothing, so show the defaults."""
    if metadata is None:
        return {}
    defaults = {spec.key: spec.default for spec in metadata.options}
    saved = _read_kv(config) or {}
    specs = {spec.key: spec for spec in metadata.options}
    if all(key in specs and specs[key].accepts(value) for key, value in saved.items()):
        return {**defaults, **saved}
    return defaults


def _tail(path: Path) -> bytes:
    """The end of a log, where its latest record is; empty when missing."""
    try:
        with open(path, "rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - _TAIL_BYTES))
            return stream.read(_TAIL_BYTES)
    except OSError:
        return b""


def _quarantine(state_dir: Path) -> Quarantine:
    """The loader's view of state/<id>/fuse.log (pilot_fuse_open): the latest record is the line before the final LF.

    A latest ARMED becomes TRIPPED at boot, and a torn, blank or unreadable latest record stays skipped.
    """
    tail = _tail(state_dir / "fuse.log")
    if not tail:
        return "none"
    record = None
    if tail.endswith(b"\n"):
        line = tail[:-1].rsplit(b"\n", 1)[-1].removesuffix(b"\r")
        record = _FUSE.fullmatch(line.decode("ascii", "replace"))
    if record and record.group(1) in ("COMPLETE", "RETRY"):
        return "none"
    token = _read_token(state_dir / "retry")
    if token and (record is None or token != record.group(2)):
        return "retry-pending"
    return "tripped"


def _read_token(path: Path) -> str | None:
    try:
        token = (_read_at_most(path, 64) or b"").decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return token if _TOKEN.fullmatch(token) else None


def _last_result(log: Path) -> str | None:
    for line in reversed(_tail(log).decode("ascii", "replace").splitlines()):
        if "result=" in line:
            text = "".join(ch if ch.isprintable() else "?" for ch in line.strip())
            return text[:_RESULT_CHARS]
    return None


def _write_verified(target: Path, data: bytes) -> None:
    """Writes a temporary file next to target, replaces target with it, then reads target back."""
    temp = target.with_name(target.name + ".tmp")
    try:
        with open(temp, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    except OSError as error:
        temp.unlink(missing_ok=True)
        raise CardError("WRITE_FAILED", f"Couldn't write {target.name}: {error.strerror or error}") from None
    if target.read_bytes() != data:
        raise CardError("WRITE_FAILED", f"{target.name} reads back differently from what was written.",
                        "The card may be failing; try another card.")
