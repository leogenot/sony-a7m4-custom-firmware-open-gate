"""Open gate as a card module (plans/card-loader.md, milestone M2): the generated headers
native/card-loader/modules/open_gate/ builds from.

    og_config.h  beta's camera constants (a7m4/open_gate.py _config_header: native/open-gate/layout.json and
                 stored_record.json), which native/open-gate/og_mem.c reads
    og_module.h  the site image (beta's four presets with step 1 prepended as CP RAM writes) as og_sites[], the
                 stock 6.02 native_mode() guard, and the opt-in dead/hot-pixel fix (ddx_fix) as CP RAM words

Both are committed so the M1 build stays one zig call per module; tests/test_open_gate_module.py regenerates them from
the kit designs and requires the committed bytes. Offline only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .common import require
from .open_gate import _config_header
from .open_gate_sites import _STORED_RECORD, STEP1, Run, SiteImage, Space, compile_image, load_design, runs_of
from .open_gate_sites import _layout as _open_gate_layout

_ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = _ROOT / "native/card-loader/modules/open_gate"

# native_mode(), the dial getter, in stock 6.02 appFw.so (SHA-256 below; the card-loader's pinned input):
# adrp x0, 0x7fcd000 ; mov x1, #0xd798 ; add x0, x0, #0xd20 ; add x0, x0, x1 ; ret
APPFW_SHA256 = "1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2"
NATIVE_MODE_VA = 0x28ecdf8
NATIVE_MODE_WORDS = bytes.fromhex("00b702b001f39ad2008034910000018bc0035fd6")
SENCORE = "libsencore.so"   # defines dmm_alloc, dmm_free and sen_dma_transfer on stock 6.02

# ArcaneLantern's open-gate dead/hot-pixel fix, ddxbase_a7iv_v1 (kit 473a684, contrib/a7iv/ddxbase, Issue #18), in its
# apply order: the cave (39 Thumb-2 words in cpapp-b.bin's dead-zero .text tail, unreachable on their own), then the
# commit word at 0x7d9ea4 that branches into it. The designs are pinned here, not in native/open-gate/layout.json
# (beta's build manifest); both name stock 6.02 CPAPP-B.BIN as their cpapp_sha256.
DDX_DESIGNS = {"ddxbase_a7iv_cave_v1": "f3e38633316a4bce2314ccc85c23a7edfd76c1eac3e36b0ceed79a39695f5dc5",
               "ddxbase_a7iv_commit_v1": "7e7369035e47595481390ec56b9f70db9799d424de5869e1fcaef7ae8299eddf"}
CPAPP_SHA256 = "7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b"
_WORD, _GUARD = 4, 16


def step1_runs(designs: Path) -> tuple:
    """Step 1 (dmmwb4688_v1) as CP RAM runs at the kit's ram_address, in the design's order."""
    design = load_design(designs, STEP1)
    sites = [{k: v for k, v in site.items() if k != "file_offset_of_the_same_field"} for site in design["sites"]]
    return tuple(runs_of({"sites": sites}, None))


def module_image(designs: Path) -> SiteImage:
    return compile_image(designs, _STORED_RECORD, prepend=step1_runs(designs))


def ddx_fix(designs: Path) -> tuple[tuple[Run, ...], tuple[tuple[int, bytes], ...]]:
    """The fix's CP RAM words in apply order (the cave, then the commit word last) and the designs' 16-byte guards,
    from the kit's two design JSONs, each refused unless its SHA-256 is the pinned one."""
    sites: list[Run] = []
    guards: list[tuple[int, bytes]] = []
    for name, pin in DDX_DESIGNS.items():
        data = (Path(designs) / f"{name}.json").read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        require(actual == pin, "OG_DESIGN", f"{name}.json: SHA-256 {actual} is not the pinned {pin}")
        design = json.loads(data)
        require(design.get("design") == name and design.get("kind") == "ram_words"
                and design.get("cpapp_sha256") == CPAPP_SHA256, "OG_DESIGN",
                f"{name}.json is not RAM words for stock 6.02's cpapp-b.bin")
        sites += [Run(Space.CP, int(s["ram_address"], 16), bytes.fromhex(s["old"]), bytes.fromhex(s["new"]))
                  for s in design["sites"]]
        guards += [(int(g["ram_address"], 16), bytes.fromhex(g["bytes"])) for g in design["guards"]]
    cave = sites[:-1]
    require(all(r.addr % _WORD == 0 and len(r.old) == len(r.new) == _WORD for r in sites)
            and all(len(b) == _GUARD for _, b in guards), "OG_DESIGN",
            "ddx_fix's sites are not aligned words, or its guards are not 16 bytes")
    require(all(b.addr == a.addr + _WORD for a, b in zip(cave, cave[1:])) and all(r.old == bytes(_WORD) for r in cave),
            "OG_DESIGN", "ddx_fix's cave is not one run of zero words")
    return tuple(sites), tuple(guards)


def _c_bytes(data: bytes) -> str:
    return "\n".join("    " + "".join(f"0x{b:02x}," for b in data[i:i + 16]) for i in range(0, len(data), 16))


def _c_list(data: bytes) -> str:
    return "{" + ",".join(f"0x{b:02x}" for b in data) + "}"


def _ddx_header(designs: Path) -> str:
    sites, guards = ddx_fix(designs)
    rows = "\n".join(f"    {{{{OG_CP, 0, {len(r.old)}, {r.addr:#x}u}}, {_c_list(r.old)}, {_c_list(r.new)}}},"
                     for r in sites)
    guard_rows = "\n".join(f"    {{{addr:#x}u, {_c_list(data)}}}," for addr, data in guards)
    cave, commit = DDX_DESIGNS
    return ("/* ddx_fix: ArcaneLantern's open-gate dead/hot-pixel fix (ddxbase_a7iv_v1, Issue #18), opt-in.\n"
            f" * The CP RAM words of {cave}, then {commit}'s commit word last, in apply order, and the\n"
            " * designs' 16-byte guards. Every old value and guard is stock 6.02 CPAPP-B.BIN's,\n"
            f" * SHA-256 {CPAPP_SHA256}. */\n"
            "typedef struct { og_run run; uint8_t old[4], new[4]; } ogm_ddx_site;   /* og_old/og_new read old, new */\n"
            "typedef struct { uint32_t addr; uint8_t bytes[16]; } ogm_ddx_guard;\n\n"
            f"static const ogm_ddx_site ogm_ddx_sites[{len(sites)}] = {{\n{rows}\n}};\n\n"
            f"static const ogm_ddx_guard ogm_ddx_guards[{len(guards)}] = {{\n{guard_rows}\n}};\n\n")


def headers(designs: Path) -> dict[str, str]:
    image = module_image(designs).encode()
    config = _config_header(_open_gate_layout(), json.loads(_STORED_RECORD.read_text("utf-8")))
    module = ("/* Generated by a7m4/open_gate_module.py from the kit designs and native/open-gate/stored_record.json;\n"
              " * tests/test_open_gate_module.py regenerates it. Do not edit. */\n"
              "#ifndef OG_MODULE_H\n#define OG_MODULE_H\n#include <stdint.h>\n"
              '#include "../../../open-gate/og_internal.h"   /* og_run, OG_CP */\n\n'
              f'#define OGM_APPFW_SHA256 "{APPFW_SHA256}"\n'
              f"#define OGM_NATIVE_MODE_VA {NATIVE_MODE_VA:#x}u\n"
              f'#define OGM_SENCORE "{SENCORE}"\n\n'
              f"static const uint8_t ogm_native_mode_words[{len(NATIVE_MODE_WORDS)}] = {{\n"
              f"{_c_bytes(NATIVE_MODE_WORDS)}\n}};\n\n"
              f"/* {len(image)} bytes: a7m4/open_gate_sites.py SiteImage, read through og_image.h. */\n"
              f"const uint8_t og_sites[{len(image)}] __attribute__((aligned(8))) = {{\n{_c_bytes(image)}\n}};\n\n"
              f"{_ddx_header(designs)}"
              "#endif\n")
    return {"og_config.h": config, "og_module.h": module}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--designs", type=Path, required=True, help="the kit's windows/tools/modding/designs")
    args = parser.parse_args()
    for name, text in headers(args.designs).items():
        (MODULE_DIR / name).write_text(text, "utf-8")
        print(MODULE_DIR / name)


if __name__ == "__main__":
    main()
