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

_R_AARCH64_RELATIVE = 1027

# The generated PRM_*/VAL_* name-pointer array (relocated string pointers, 8 bytes each), indexed by
# param_and_value_id. prm_name() reads it; it resolves value nodes (VAL_*) as well as parameters (PRM_*).
NAME_TABLE = 0x575DFE0
# The type table [0x5a27710] -> 0x43a3e88 (8-byte entries {kind, value}, indexed by param_and_value_id). A value node
# has kind 4 and holds its enum value; set_inh_status's inhibit counter is indexed by that same id.
TYPE_TABLE_SLOT = 0x5A27710

# exclusion_manager::set_inh_status(mgr, src, target, inhibit) and its 1->0 clear listener notify_inh_status.
SET_INH_STATUS_VA = 0x24D0514
NOTIFY_INH_STATUS_VA = 0x24D03C8
# The live exclusion_manager instance pointer, read from appFw.so .bss. run_exclusion reaches it as
#   adrp x24, 0x7fc6000 (0x252fb88) ; ldr x0, [x24, #0xaf8] (0x252fc34)  => .bss 0x7fc6af8.
# Both words are guarded, so the module only trusts the slot on a build whose code still computes it.
MANAGER_ADRP_VA = 0x252FB88
MANAGER_LDR_VA = 0x252FC34

# The model-difference registry (tests/test_cine_ei_map.py): 16-byte records {body ptr, rule id, target param id}.
# The number of records targeting Log Shooting (0x3a3) caps how many rules can raise one of its counters; it is the
# sanity ceiling the write step refuses above (a larger live counter means a state it did not expect).
REGISTRY_BEGIN = 0x51600D0
REGISTRY_END = 0x54A61E0
LOG_SHOOTING_PARAM = 0x3A3

# Log Shooting's own value nodes (param 0x3a3). Class LS omits Log Shooting, so the exclusion manager inhibits values
# 1..3; the write step lowers exactly these counters. The ids are derived from the name + type tables, not assumed.
TARGET_VALUES = (
    (1, "VAL_setting_log_shooting_LOG_SHOOTING_FLEXIBLE_ISO", "Flexible ISO"),
    (2, "VAL_setting_log_shooting_LOG_SHOOTING_CINE_EI_QUICK", "Cine EI Quick"),
    (3, "VAL_setting_log_shooting_LOG_SHOOTING_CINE_EI", "Cine EI"),
)


@dataclass(frozen=True)
class Guard:
    va: int
    words: int
    what: str


# Stock 6.02 code whose words must read back unchanged before either module reads .bss or calls Sony's code.
GUARDS = (
    Guard(0x24D0514, 42, "exclusion_manager::set_inh_status: counter base, ++/-- and notify tail-calls (0x24d0514..0x24d05bb)"),
    Guard(0x24D03C8, 42, "exclusion_manager::notify_inh_status: the 1->0 clear listener dispatch (0x24d03c8..0x24d046f)"),
    Guard(MANAGER_ADRP_VA, 1, "exclusion_manager instance: adrp x24, 0x7fc6000"),
    Guard(MANAGER_LDR_VA, 1, "exclusion_manager instance: ldr x0, [x24, #0xaf8]"),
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


def _ldr_imm(word: int) -> int:
    """Byte offset of an ldr (unsigned immediate, 64-bit): ldr xt, [xn, #imm]."""
    require(word & 0xFFC00000 == 0xF9400000, "CINE_EI_INPUT", f"{word:#010x} is not ldr (64-bit, unsigned imm)")
    return ((word >> 10) & 0xFFF) * 8


@dataclass(frozen=True)
class Target:
    pv_id: int    # value-node param_and_value_id; the inhibit counter index
    value: int    # the Log Shooting enum value (1 Flexible ISO, 2 Cine EI Quick, 3 Cine EI)
    label: str


def _name(elf: "_Elf", relocs: dict, i: int) -> str | None:
    info = relocs.get(NAME_TABLE + i * 8)
    if info is None or info[0] != _R_AARCH64_RELATIVE:
        return None
    o = elf.offset(info[1], 1)
    return elf.data[o:elf.data.index(b"\0", o)].decode("latin1")


def _type_entry(elf: "_Elf", relocs: dict, i: int) -> tuple[int, int]:
    base = relocs[TYPE_TABLE_SLOT][1]
    return struct.unpack("<II", elf.read(base + i * 8, 8))  # (kind, value)


def targets(appfw: bytes) -> tuple[Target, ...]:
    """Log Shooting's value-node ids, derived from the name table and checked against the type table."""
    require(hashlib.sha256(appfw).hexdigest() == APPFW_SHA256, "CINE_EI_INPUT", "appFw.so is not stock 6.02's")
    elf = _Elf(appfw)
    relocs = elf.relocations()
    by_name = {}
    i = 0
    while relocs.get(NAME_TABLE + i * 8) is not None:
        by_name[_name(elf, relocs, i)] = i
        i += 1
    out = []
    for value, name, label in TARGET_VALUES:
        pv_id = by_name.get(name)
        require(pv_id is not None, "CINE_EI_INPUT", f"{name} is not in the name table")
        kind, val = _type_entry(elf, relocs, pv_id)
        require(kind == 4 and val == value, "CINE_EI_INPUT",
                f"type[{pv_id}] is {kind},{val}, not value node {value}")
        out.append(Target(pv_id, value, label))
    return tuple(out)


def manager(appfw: bytes) -> int:
    """The exclusion_manager instance pointer's .bss VA, decoded from run_exclusion's adrp + ldr."""
    require(hashlib.sha256(appfw).hexdigest() == APPFW_SHA256, "CINE_EI_INPUT", "appFw.so is not stock 6.02's")
    elf = _Elf(appfw)
    adrp, ldr = struct.unpack("<I", elf.read(MANAGER_ADRP_VA, 4))[0], struct.unpack("<I", elf.read(MANAGER_LDR_VA, 4))[0]
    require(adrp & 0x1F == (ldr >> 5) & 0x1F, "CINE_EI_INPUT", "the manager ldr base is not the adrp register")
    return _adrp(adrp, MANAGER_ADRP_VA) + _ldr_imm(ldr)


def inhibit_ceiling(appfw: bytes) -> int:
    """How many model-difference registry records target Log Shooting (0x3a3): the counter sanity ceiling."""
    elf = _Elf(appfw)
    rows = elf.read(REGISTRY_BEGIN, REGISTRY_END - REGISTRY_BEGIN)
    return sum(1 for off in range(0, len(rows), 16)
               if struct.unpack_from("<I", rows, off + 12)[0] == LOG_SHOOTING_PARAM)


def header(appfw: bytes) -> str:
    lay = layout(appfw)
    mgr = manager(appfw)
    tgs = targets(appfw)
    ceiling = inhibit_ceiling(appfw)
    flat, rows, at = [], [], 0
    for g in GUARDS:
        words = _words(appfw, g)
        rows.append(f"    {{{g.va:#x}u, {at}u, {g.words}u}},  /* {g.what} */")
        flat += words
        at += g.words
    body = "\n".join("    " + ", ".join(f"{w:#010x}u" for w in flat[i:i + 6]) + "," for i in range(0, len(flat), 6))
    params = "\n".join(f'    {{{pid:#x}u, "{name}"}},' for pid, name in PARAMS)
    tgt_rows = "\n".join(f'    {{{t.pv_id}u, {t.value}u, "{t.label}"}},' for t in tgs)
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
            "/* The live exclusion_manager instance pointer (appFw.so .bss VA; the module adds the load base), and the\n"
            " * exclusion_manager::set_inh_status method the write step calls to lower a counter through Sony's code. */\n"
            f"#define CINE_EI_MANAGER {mgr:#x}u\n"
            f"#define CINE_EI_SET_INH_STATUS {SET_INH_STATUS_VA:#x}u\n"
            f"#define CINE_EI_MAX_INHIBIT {ceiling}u   /* model-difference records targeting Log Shooting (0x3a3) */\n\n"
            "/* Code that must hold its stock 6.02 words before .bss is read or Sony's code is called: "
            "words[first .. first + count). */\n"
            "typedef struct {\n    uint32_t va;\n    uint32_t first;\n    uint32_t count;\n} cine_ei_guard;\n\n"
            f"static const cine_ei_guard cine_ei_guards[{len(GUARDS)}] = {{\n" + "\n".join(rows) + "\n};\n\n"
            f"static const uint32_t cine_ei_guard_words[{len(flat)}] = {{\n{body}\n}};\n\n"
            "/* Parameters whose value-array entry cine_ei_probe.so logs. */\n"
            "typedef struct {\n    uint32_t id;\n    const char *name;\n} cine_ei_param;\n\n"
            f"static const cine_ei_param cine_ei_params[{len(PARAMS)}] = {{\n{params}\n}};\n\n"
            "/* Log Shooting values the LS-class gate inhibits; cine_ei.so lowers each counter (index = pv_id) by 1. */\n"
            "typedef struct {\n    uint32_t pv_id;\n    uint32_t value;\n    const char *name;\n} cine_ei_target;\n\n"
            f"static const cine_ei_target cine_ei_targets[{len(tgs)}] = {{\n{tgt_rows}\n}};\n\n"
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
