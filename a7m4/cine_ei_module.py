"""The Cine EI card modules (plans/card-loader.md, milestone M5, route B): the generated header
native/card-loader/modules/cine_ei/ builds cine_ei_probe.so and cine_ei.so from.

    cine_ei_module.h  the stock 6.02 instruction words both modules check before they read the exclusion manager's
                      live state, and where that state lives in appFw.so's .bss (relative to its load base)

Sony's Log Shooting gate for the A7 IV (class LS) is a boot-time inhibit counter, not file data
(methods/19-cine-ei-module, "Premise (part 3)"). exclusion::exclusion_manager keeps one u32 counter per
param_and_value_id in .bss; set_inh_status (0x24d0514) raises it for an inhibit and lowers it for a clear, and init
(0x24d2118) clears the counter array and builds the per-parameter value array. Both addresses and both sizes are read
from those instructions here, not assumed:

    counters  adrp x19, 0x7f90000 / add x19, x19, #0x128 in set_inh_status; memset size 0x1c13c in init (4 bytes each)
    values    adrp x21, 0x7fac000 / add x19, x21, #0x268 in init; 4402 entries (mov x0, #0x1132) of 0x18 bytes

The guards cover every word these constants come from, so a module reading them on another build reads nothing.

The header is committed so the M1 build stays one zig call per module; tests/test_cine_ei_module.py regenerates it
from stock 6.02's appFw.so and requires the committed bytes. Offline only.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from .common import require
from .menu_module import _Elf

_ROOT = Path(__file__).resolve().parents[1]
MODULE_DIR = _ROOT / "native/card-loader/modules/cine_ei"
HEADER = "cine_ei_module.h"

APPFW_SHA256 = "1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2"


@dataclass(frozen=True)
class Guard:
    va: int
    words: int
    what: str


# Stock 6.02 code whose words must read back unchanged before either module reads .bss.
GUARDS = (
    Guard(0x24D0514, 12, "exclusion_manager::set_inh_status: counter base and ++ (0x24d0514..0x24d0543)"),
    Guard(0x24D2118, 46, "exclusion_manager::init: value array base, its 4402 entries and stride (0x24d2118..0x24d21cf)"),
    Guard(0x24D21F8, 6, "exclusion_manager::init: counter array clear (0x24d21f8..0x24d220f)"),
)

# The parameters whose value-array entries the probe logs (tests/test_cine_ei_map.py pins the names).
PARAMS = (
    (0x3A3, "setting_log_shooting"),
    (0x3A9, "setting_base_sensitivity"),
    (0xB42, "setting_exposure_index_base_iso_auto"),
    (0xB43, "setting_exposure_index_base_iso_low"),
    (0xB44, "setting_exposure_index_base_iso_high"),
    (0xB45, "setting_base_iso_switch_ei"),
)


def _adrp(word: int, pc: int) -> int:
    require(word & 0x9F000000 == 0x90000000, "CINE_EI_INPUT", f"{pc:#x} is not adrp")
    imm = (((word >> 5) & 0x7FFFF) << 2) | ((word >> 29) & 3)
    if imm & (1 << 20):
        imm -= 1 << 21
    return (pc & ~0xFFF) + (imm << 12)


def _add_imm(word: int) -> int:
    require(word & 0xFFC00000 == 0x91000000, "CINE_EI_INPUT", f"{word:#010x} is not add (immediate)")
    return (word >> 10) & 0xFFF


def _movz(word: int) -> tuple[int, int]:
    """(imm16, shift) of a 64-bit movz/movk."""
    return (word >> 5) & 0xFFFF, ((word >> 21) & 3) * 16


@dataclass(frozen=True)
class Layout:
    counters: int        # .bss VA of the u32 inhibit counter array, indexed by param_and_value_id
    counter_count: int
    values: int          # .bss VA of the per-parameter value array
    value_stride: int
    param_count: int


def layout(appfw: bytes) -> Layout:
    """The exclusion manager's .bss arrays, decoded from stock 6.02's set_inh_status and init."""
    require(hashlib.sha256(appfw).hexdigest() == APPFW_SHA256, "CINE_EI_INPUT", "appFw.so is not stock 6.02's")
    elf = _Elf(appfw)

    def word(va):
        return struct.unpack("<I", elf.read(va, 4))[0]

    counters = _adrp(word(0x24D052C), 0x24D052C) + _add_imm(word(0x24D0538))
    require(counters == _adrp(word(0x24D21F8), 0x24D21F8) + _add_imm(word(0x24D2200)), "CINE_EI_INPUT",
            "set_inh_status and init disagree on the counter array")
    (lo, s0), (hi, s1) = _movz(word(0x24D21FC)), _movz(word(0x24D2204))
    require(word(0x24D21FC) >> 23 == 0x1A5 and word(0x24D2204) >> 23 == 0x1E5 and (s0, s1) == (0, 16),
            "CINE_EI_INPUT", "init's memset size is not mov/movk")
    size = lo | hi << s1
    require(size % 4 == 0, "CINE_EI_INPUT", "the counter array is not whole u32s")
    values = _adrp(word(0x24D2130), 0x24D2130) + _add_imm(word(0x24D2148))
    count, _ = _movz(word(0x24D21B8))
    stride = _add_imm(word(0x24D21C8))
    return Layout(counters, size // 4, values, stride, count)


def _words(appfw: bytes, guard: Guard) -> tuple[int, ...]:
    return struct.unpack(f"<{guard.words}I", _Elf(appfw).read(guard.va, 4 * guard.words))


def header(appfw: bytes) -> str:
    lay = layout(appfw)
    flat, rows, at = [], [], 0
    for g in GUARDS:
        words = _words(appfw, g)
        rows.append(f"    {{{g.va:#x}u, {at}u, {g.words}u}},  /* {g.what} */")
        flat += words
        at += g.words
    body = "\n".join("    " + ", ".join(f"{w:#010x}u" for w in flat[i:i + 6]) + "," for i in range(0, len(flat), 6))
    params = "\n".join(f'    {{{pid:#x}u, "{name}"}},' for pid, name in PARAMS)
    return ("/* Generated by a7m4/cine_ei_module.py from stock 6.02's appFw.so; tests/test_cine_ei_module.py regenerates\n"
            " * it. Do not edit. */\n"
            "#ifndef CINE_EI_MODULE_H\n#define CINE_EI_MODULE_H\n#include <stdint.h>\n\n"
            f'#define CINE_EI_APPFW_SHA256 "{APPFW_SHA256}"\n\n'
            "/* exclusion::exclusion_manager's live state in appFw.so's .bss (VA; the module adds the load base). */\n"
            f"#define CINE_EI_COUNTERS {lay.counters:#x}u       /* u32 inhibit counter per param_and_value_id */\n"
            f"#define CINE_EI_COUNTER_COUNT {lay.counter_count}u\n"
            f"#define CINE_EI_VALUES {lay.values:#x}u         /* per-parameter value array */\n"
            f"#define CINE_EI_VALUE_STRIDE {lay.value_stride}u\n"
            f"#define CINE_EI_PARAM_COUNT {lay.param_count}u\n\n"
            "/* Code that must hold its stock 6.02 words before .bss is read: words[first .. first + count). */\n"
            "typedef struct {\n    uint32_t va;\n    uint32_t first;\n    uint32_t count;\n} cine_ei_guard;\n\n"
            f"static const cine_ei_guard cine_ei_guards[{len(GUARDS)}] = {{\n" + "\n".join(rows) + "\n};\n\n"
            f"static const uint32_t cine_ei_guard_words[{len(flat)}] = {{\n{body}\n}};\n\n"
            "/* Parameters whose value-array entry cine_ei_probe.so logs. */\n"
            "typedef struct {\n    uint32_t id;\n    const char *name;\n} cine_ei_param;\n\n"
            f"static const cine_ei_param cine_ei_params[{len(PARAMS)}] = {{\n{params}\n}};\n\n"
            "#endif\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--appfw", type=Path, required=True, help="stock 6.02 nflasha15 lib/appFw.so")
    args = parser.parse_args()
    text = header(args.appfw.read_bytes())
    MODULE_DIR.mkdir(parents=True, exist_ok=True)
    (MODULE_DIR / HEADER).write_text(text, "utf-8")
    print(MODULE_DIR / HEADER)


if __name__ == "__main__":
    main()
