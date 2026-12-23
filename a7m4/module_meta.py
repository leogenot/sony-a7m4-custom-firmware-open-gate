"""Card module metadata: reads a module's .pilot.meta section from its file bytes (docs/card-layout.md).

The layout is PilotMetaHeader in native/card-loader/pilot.h: a 64-byte little-endian header, then json_length bytes
of JSON. Only bytes are read, never module code.
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import re
import struct
from typing import Literal

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile

from .common import ToolError

META_SECTION = ".pilot.meta"
META_MAGIC = b"PILOTMETA\0"
META_FORMAT = 1
HEADER_BYTES = 64

_HEADER = struct.Struct("<10sHIIII32sI")
_ID = re.compile(r"[a-z0-9_-]{1,31}")
_KEY = re.compile(r"[a-z0-9_]{1,31}")        # config.txt keys (docs/card-layout.md)
_VALUE = re.compile(r"[A-Za-z0-9._-]{1,31}")  # config.txt values
_INT = re.compile(r"-?[0-9]{1,9}")
_FIRMWARE = re.compile(r"[0-9]{1,2}\.[0-9]{2}")
_MAX_JSON = 16 * 1024
_MAX_OPTIONS = 16
_MAX_CHOICES = 16
_MAX_TEXT = 80
_BOOL = ("on", "off")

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
        if not isinstance(value, str) or not _VALUE.fullmatch(value):
            return False
        if self.type == "int":
            if not _INT.fullmatch(value):
                return False
            number = int(value)
            return (self.minimum is None or number >= self.minimum) and (self.maximum is None or number <= self.maximum)
        return value in self.choices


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
    section = _meta_section(so)
    if len(section) < HEADER_BYTES:
        raise MetaError("META_SHORT", f"{META_SECTION} is {len(section)} bytes, shorter than its 64-byte header.")
    magic, fmt, abi, min_loader, min_api_size, needs, raw_id, json_length = _HEADER.unpack_from(section)
    if magic != META_MAGIC:
        raise MetaError("META_MAGIC", f"{META_SECTION} doesn't start with PILOTMETA.")
    if fmt != META_FORMAT:
        raise MetaError("META_FORMAT", f"{META_SECTION} format {fmt} isn't supported (expected {META_FORMAT}).")
    module_id = _header_id(raw_id)
    if json_length > _MAX_JSON or HEADER_BYTES + json_length > len(section):
        raise MetaError("META_JSON", f"{META_SECTION} says {json_length} bytes of JSON, more than the section holds.")
    try:
        document = json.loads(section[HEADER_BYTES:HEADER_BYTES + json_length].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise MetaError("META_JSON", f"{META_SECTION} JSON is invalid: {error}") from None
    if not isinstance(document, dict):
        raise MetaError("META_JSON", f"{META_SECTION} JSON must be one object.")
    method = document.get("method")
    if method is not None and not (_is_int(method) and 0 <= method <= 99):
        raise MetaError("META_JSON", "method must be an Erlla method number or null.")
    status = document.get("status")
    if status not in ("untested", "camera-tested"):
        raise MetaError("META_JSON", "status must be untested or camera-tested.")
    firmware = document.get("firmware")
    if not isinstance(firmware, str) or not _FIRMWARE.fullmatch(firmware):
        raise MetaError("META_JSON", "firmware must look like 6.02.")
    options = document.get("options", [])
    if not isinstance(options, list) or len(options) > _MAX_OPTIONS:
        raise MetaError("META_JSON", f"options must be a list of at most {_MAX_OPTIONS}.")
    specs = tuple(_option(item) for item in options)
    keys = [spec.key for spec in specs]
    if len(set(keys)) != len(keys):
        raise MetaError("META_JSON", "option keys must be unique.")
    return ModuleMetadata(
        id=module_id, name=_text(document.get("name"), "name"), method=method, status=status, firmware=firmware,
        abi=abi, min_loader=min_loader, min_api_size=min_api_size, needs=needs, options=specs,
    )


def _meta_section(so: bytes) -> bytes:
    try:
        elf = ELFFile(io.BytesIO(so))
        if elf.elfclass != 64 or not elf.little_endian or elf["e_machine"] != "EM_AARCH64":
            raise MetaError("NOT_AARCH64", "The file isn't a 64-bit little-endian aarch64 ELF.")
        section = elf.get_section_by_name(META_SECTION)
        if section is None or section["sh_type"] != "SHT_PROGBITS":
            raise MetaError("NO_META", f"The file has no {META_SECTION} section.")
        if section["sh_size"] > HEADER_BYTES + _MAX_JSON + 64:
            raise MetaError("META_JSON", f"{META_SECTION} is larger than any valid metadata.")
        data = section.data()
    except MetaError:
        raise
    except (ELFError, struct.error, ValueError, KeyError, IndexError, AttributeError, TypeError) as error:
        raise MetaError("NOT_ELF", f"The file isn't a readable ELF: {error}") from None
    if len(data) != section["sh_size"]:
        raise MetaError("META_SHORT", f"{META_SECTION} runs past the end of the file.")
    return data


def _header_id(raw: bytes) -> str:
    end = raw.find(b"\0")
    module_id = raw[:end].decode("ascii", "replace") if end >= 0 else ""
    if not _ID.fullmatch(module_id):
        raise MetaError("META_ID", "The metadata id must be [a-z0-9_-]{1,31}, NUL-terminated.")
    return module_id


def _option(item: object) -> OptionSpec:
    if not isinstance(item, dict):
        raise MetaError("META_JSON", "each option must be an object.")
    key = item.get("key")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise MetaError("META_JSON", "an option key must be [a-z0-9_]{1,31}.")
    kind = item.get("type")
    default = item.get("default")
    title = _text(item.get("title"), f"option {key} title")
    if kind == "bool":
        spec = OptionSpec(key, title, "bool", default, _BOOL)
    elif kind == "enum":
        choices = item.get("choices")
        if (not isinstance(choices, list) or not 1 <= len(choices) <= _MAX_CHOICES
                or not all(isinstance(c, str) and _VALUE.fullmatch(c) for c in choices)
                or len(set(choices)) != len(choices)):
            raise MetaError("META_JSON", f"option {key} needs 1 to {_MAX_CHOICES} unique choices.")
        spec = OptionSpec(key, title, "enum", default, tuple(choices))
    elif kind == "int":
        low, high = item.get("min"), item.get("max")
        if not all(v is None or (_is_int(v) and abs(v) < 10**9) for v in (low, high)) or (
                low is not None and high is not None and low > high):
            raise MetaError("META_JSON", f"option {key} has an invalid min or max.")
        spec = OptionSpec(key, title, "int", default, (), low, high)
    else:
        raise MetaError("META_JSON", f"option {key} type must be bool, enum or int.")
    if not spec.accepts(default):
        raise MetaError("META_JSON", f"option {key} default isn't a value it accepts.")
    return spec


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= _MAX_TEXT or not value.isprintable():
        raise MetaError("META_JSON", f"{field} must be printable text of 1 to {_MAX_TEXT} characters.")
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
