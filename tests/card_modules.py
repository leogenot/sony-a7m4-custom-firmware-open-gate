"""Module files for the card tests: the real aarch64 sample module, with its .pilot.meta header and JSON rewritten."""
import json
from pathlib import Path
import struct

SAMPLE = Path(__file__).parent / "fixtures" / "card" / "sample.so"
SAMPLE_BYTES = SAMPLE.read_bytes()
META_OFFSET = SAMPLE_BYTES.index(b"PILOTMETA\0")
JSON_ROOM = SAMPLE_BYTES.index(b"\0", META_OFFSET + 64) - (META_OFFSET + 64)


def module_bytes(id="sample", abi=3, min_loader=1, min_api_size=88, needs=0x84, document=None):
    """The sample module with another header and, if given, a JSON document no longer than the original."""
    data = bytearray(SAMPLE_BYTES)
    struct.pack_into("<IIII32s", data, META_OFFSET + 12, abi, min_loader, min_api_size, needs, id.encode())
    if document is not None:
        text = json.dumps(document, separators=(",", ":")).encode()
        assert len(text) <= JSON_ROOM, "the sample module has no room for this much JSON"
        data[META_OFFSET + 64:META_OFFSET + 64 + JSON_ROOM] = text.ljust(JSON_ROOM, b"\0")
        struct.pack_into("<I", data, META_OFFSET + 60, len(text))
    return bytes(data)
