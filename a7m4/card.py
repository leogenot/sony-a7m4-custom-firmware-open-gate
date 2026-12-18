"""The module card as the desktop picker sees it (docs/card-layout.md).

The only Python code that knows the card tree. The picker's page and app shell call CardPicker and render the
CardView it returns; they never touch card paths. Nothing here talks to the camera.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .common import ToolError
from .module_meta import ModuleMetadata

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


class CardPicker:
    """One selected card. Every method re-checks the card is still the one selected, and returns the fresh view."""

    def __init__(self, root: Path, releases: ReleaseAssets) -> None:
        raise NotImplementedError

    def inspect(self) -> CardView:
        raise NotImplementedError

    def set_enabled(self, module: ModuleId, enabled: bool) -> CardView:
        """Moves pilot/<id>.so to or from pilot/off/; refuses to turn on a known-incompatible or broken module."""
        raise NotImplementedError

    def save_options(self, module: ModuleId, values: Mapping[str, OptionValue]) -> CardView:
        """Validates against the module's schema, then writes modules/<id>/config.txt (temp file, replace, read back)."""
        raise NotImplementedError

    def retry(self, module: ModuleId) -> CardView:
        """Writes a fresh token to state/<id>/retry so the loader tries a quarantined module once more."""
        raise NotImplementedError

    def stage_loader(self, release: str, replace: bool = False) -> CardView:
        """Copies the release's verified BODYDATA.DAT to the card root and writes pilot/update.txt.

        A different existing BODYDATA.DAT is replaced only with replace=True.
        """
        raise NotImplementedError
