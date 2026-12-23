"""Card module metadata: reads a module's .pilot.meta section from its file bytes (docs/card-layout.md).

The layout is PilotMetaHeader in native/card-loader/pilot.h: a 64-byte little-endian header, then json_length bytes
of JSON. Only bytes are read, never module code.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .common import ToolError

META_SECTION = ".pilot.meta"
META_MAGIC = b"PILOTMETA\0"
META_FORMAT = 1
HEADER_BYTES = 64

OptionType = Literal["bool", "enum", "int"]
Status = Literal["untested", "camera-tested"]


@dataclass(frozen=True)
class OptionSpec:
    key: str
    title: str
    type: OptionType
    default: str                    # as written in config.txt
    choices: tuple[str, ...] = ()   # enum only; bool is ("on", "off")
    minimum: int | None = None      # int only
    maximum: int | None = None      # int only

    def accepts(self, value: str) -> bool:
        """Whether config.txt may hold `value` for this option."""
        raise NotImplementedError


@dataclass(frozen=True)
class ModuleMetadata:
    id: str                         # equals the file stem
    name: str
    method: int | None              # Erlla method number
    status: Status
    firmware: str                   # stock firmware the patches target, e.g. "6.02"
    abi: int
    min_loader: int
    min_api_size: int
    needs: int                      # PILOT_FEATURE_* bits
    options: tuple[OptionSpec, ...]


class MetaError(ToolError):
    """The file is not an aarch64 ELF with a valid .pilot.meta section."""


def read_meta(so: bytes) -> ModuleMetadata:
    """Parses the .pilot.meta section of a module file; raises MetaError."""
    raise NotImplementedError
