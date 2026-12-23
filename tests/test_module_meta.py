"""read_meta on the real aarch64 sample module (tests/fixtures/card) and on malformed files."""
import struct

import pytest

from a7m4.module_meta import MetaError, OptionSpec, read_meta
from card_modules import META_OFFSET, SAMPLE_BYTES, module_bytes


def test_reads_the_sample_modules_metadata():
    meta = read_meta(SAMPLE_BYTES)
    assert (meta.id, meta.name, meta.method, meta.status, meta.firmware) == ("sample", "Sample feature", 13,
                                                                              "untested", "6.02")
    assert (meta.abi, meta.min_loader, meta.min_api_size, meta.needs) == (3, 1, 88, 0x84)
    assert meta.options == (
        OptionSpec("hs10bit", "XAVC HS 4:2:2 playback message", "bool", "on", ("on", "off")),
        OptionSpec("mode", "Open gate", "enum", "off", ("off", "4k", "5.7k")),
        OptionSpec("delay", "Delay (s)", "int", "2", (), 0, 10),
    )


def test_option_accepts_only_schema_values():
    flag, mode, delay = read_meta(SAMPLE_BYTES).options
    assert flag.accepts("off") and not flag.accepts("true")
    assert mode.accepts("5.7k") and not mode.accepts("6k")
    assert delay.accepts("10") and not delay.accepts("11") and not delay.accepts("1.5") and not delay.accepts("")
    assert not mode.accepts("4k\n") and not mode.accepts(4)


def patched(offset, value):
    data = bytearray(SAMPLE_BYTES)
    data[offset:offset + len(value)] = value
    return bytes(data)


@pytest.mark.parametrize("data, code", [
    (b"", "NOT_ELF"),
    (b"not an elf at all" * 10, "NOT_ELF"),
    (SAMPLE_BYTES[:200], "NOT_ELF"),
    (patched(18, struct.pack("<H", 62)), "NOT_AARCH64"),                     # e_machine = x86-64
    (SAMPLE_BYTES.replace(b".pilot.meta\0", b".pilot.xxxx\0"), "NO_META"),
    (patched(META_OFFSET, b"PILOTMEXX\0"), "META_MAGIC"),
    (patched(META_OFFSET + 10, struct.pack("<H", 2)), "META_FORMAT"),
    (patched(META_OFFSET + 28, b"Bad Id\0"), "META_ID"),
    (patched(META_OFFSET + 28, b"x" * 32), "META_ID"),
    (patched(META_OFFSET + 60, struct.pack("<I", 0x7fffffff)), "META_JSON"),
    (patched(META_OFFSET + 64, b"{{{"), "META_JSON"),
], ids=["empty", "text", "truncated", "x86-64", "no-section", "magic", "format", "id-chars", "id-unterminated",
        "json-length", "json-syntax"])
def test_malformed_files_raise_meta_error(data, code):
    with pytest.raises(MetaError) as caught:
        read_meta(data)
    assert caught.value.code == code


@pytest.mark.parametrize("document", [
    [1, 2],
    {"name": "x", "method": None, "status": "broken", "firmware": "6.02"},
    {"name": "x", "method": "13", "status": "untested", "firmware": "6.02"},
    {"name": "x", "method": True, "status": "untested", "firmware": "6.02"},
    {"name": "", "method": 1, "status": "untested", "firmware": "6.02"},
    {"name": "x", "method": 1, "status": "untested", "firmware": "six"},
    {"name": "x", "method": 1, "status": "untested", "firmware": "6.02", "options": {}},
    {"name": "x", "method": 1, "status": "untested", "firmware": "6.02",
     "options": [{"key": "Mode", "title": "t", "type": "bool", "default": "on"}]},
    {"name": "x", "method": 1, "status": "untested", "firmware": "6.02",
     "options": [{"key": "m", "title": "t", "type": "enum", "choices": ["a"], "default": "b"}]},
    {"name": "x", "method": 1, "status": "untested", "firmware": "6.02",
     "options": [{"key": "m", "title": "t", "type": "int", "min": 5, "max": 1, "default": "3"}]},
    {"name": "x", "method": 1, "status": "untested", "firmware": "6.02",
     "options": [{"key": "m", "title": "t", "type": "bool", "default": "on"}] * 2},
    {"name": "x", "method": 1, "status": "untested", "firmware": "6.02",
     "options": [{"key": "m", "title": "t", "type": "text", "default": "on"}]},
])
def test_invalid_json_raises_meta_error(document):
    with pytest.raises(MetaError) as caught:
        read_meta(module_bytes(document=document))
    assert caught.value.code == "META_JSON"


def test_null_method_and_no_options_are_valid():
    meta = read_meta(module_bytes(id="plain", document={
        "name": "Plain", "method": None, "status": "camera-tested", "firmware": "6.02", "future": 1}))
    assert (meta.id, meta.method, meta.status, meta.options) == ("plain", None, "camera-tested", ())
