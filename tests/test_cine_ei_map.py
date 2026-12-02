"""Method 19 (plans/card-loader.md, milestone M5): the stock 6.02 Log Shooting facts a card module `cine_ei.so` would
build on, checked against stock appFw.so. Research only: no module exists yet (methods/19-cine-ei-module/README.en.md,
"Map").

Needs the unpacked stock appFw.so (workspace layout, as tests/test_module_menu_map.py).
"""
import hashlib
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
APPFW = WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked/lib/appFw.so"
APPFW_SHA256 = "1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2"

needs_appfw = pytest.mark.skipif(not APPFW.is_file(), reason=f"unpacked stock appFw.so is not at {APPFW}")

R_AARCH64_RELATIVE = 1027
PT_LOAD, PT_DYNAMIC = 1, 2
DT_RELA, DT_RELASZ = 7, 8

# The generated PRM_* name-pointer array (sony-a7iv-feature-research/docs/PRODUCT_CLASS.md): parameter id -> name.
PRM_NAMES = 0x575DFE0
# A7 IV parameter ids for the a6700 2.00 parameters Project Wildcard's Cine EI steps touch (a6700 id in the comment).
PRM_IDS = {
    0x3A3: "PRM_setting_log_shooting",  # a6700 0x467 (Wildcard L2: values 2 Cine EI Quick, 3 Cine EI)
    0x3A9: "PRM_setting_base_sensitivity",  # a6700 0x506 Base ISO
    0xB42: "PRM_setting_exposure_index_base_iso_auto",  # a6700 0x508 EI Auto
    0xB43: "PRM_setting_exposure_index_base_iso_low",  # a6700 0x509 EI Low
    0xB44: "PRM_setting_exposure_index_base_iso_high",  # a6700 0x50a EI High
    0xB45: "PRM_setting_base_iso_switch_ei",  # a6700 0x507 Switch EI
    0x3AB: "PRM_HAITA_FEATURE_MANAGER_model_diff_setting_log_shooting",  # the product rule that omits LS
    0x3AA: "PRM_HAITA_FEATURE_MANAGER_menu_item_setting_base_sensitivity_general_shooting_mode",
}

# PRM_FEATURE_MANAGER_menu_item (id 119): the per-product menu catalogue getter and its table.
MENU_ITEM_GETTER = 0x183EE0C
MENU_ITEM_GETTER_WORDS = (0xF00210C0, 0xB9878801, 0xB000FBC0, 0x912FA000, 0xB8617800, 0xD65F03C0)
MENU_ITEM_TABLE = 0x37B7BE8
FEATURE_INDEX = {"LS": 26, "LAX": 25, "ALCIN_UUD": 24}


@pytest.fixture(scope="module")
def appfw():
    data = APPFW.read_bytes()
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phnum, = struct.unpack_from("<H", data, 0x38)
    phdrs = [struct.unpack_from("<IIQQQQQQ", data, phoff + i * 56) for i in range(phnum)]
    loads = [p for p in phdrs if p[0] == PT_LOAD]

    def offset(va):
        for _, _, off, vaddr, _, filesz, _, _ in loads:
            if vaddr <= va < vaddr + filesz:
                return va - vaddr + off
        raise AssertionError(f"{va:#x} is in no PT_LOAD")

    dynamic = next(p for p in phdrs if p[0] == PT_DYNAMIC)
    tags, at = {}, dynamic[2]
    while True:
        tag, value = struct.unpack_from("<qQ", data, at)
        at += 16
        if tag == 0:
            break
        tags.setdefault(tag, value)
    rela = offset(tags[DT_RELA])
    relocs = {}
    for i in range(tags[DT_RELASZ] // 24):
        r_offset, r_info, addend = struct.unpack_from("<QQq", data, rela + i * 24)
        if r_info & 0xFFFFFFFF == R_AARCH64_RELATIVE:
            relocs[r_offset] = addend
    return data, offset, relocs


def _cstr(data, at):
    return data[at:data.index(b"\0", at)].decode("ascii")


@needs_appfw
def test_appfw_is_stock_602(appfw):
    data, _, _ = appfw
    assert hashlib.sha256(data).hexdigest() == APPFW_SHA256


@needs_appfw
def test_log_shooting_parameters_exist_under_a7iv_ids(appfw):
    data, offset, relocs = appfw
    for prm, name in PRM_IDS.items():
        assert _cstr(data, offset(relocs[PRM_NAMES + prm * 8])) == name, hex(prm)


@needs_appfw
def test_menu_item_selects_a_per_product_catalogue_and_ls_is_catalogue_0(appfw):
    data, offset, _ = appfw
    assert struct.unpack_from("<6I", data, offset(MENU_ITEM_GETTER)) == MENU_ITEM_GETTER_WORDS
    values = {p: struct.unpack_from("<I", data, offset(MENU_ITEM_TABLE) + i * 4)[0] for p, i in FEATURE_INDEX.items()}
    assert values == {"LS": 0, "LAX": 1, "ALCIN_UUD": 2}


@needs_appfw
def test_the_log_shooting_code_ships_in_602(appfw):
    data, _, _ = appfw
    for symbol in (b"model::model_api::detail::set_log_shooting(model::setting_log_shooting_t)\0",
                   b"FUNC_exposure_index_base_iso_low_next_seq\0",
                   b"No1148_CineEIBaseISO\0"):
        assert data.count(symbol) == 1, symbol


# A 16-byte-stride table (relocated pointer + two u32 ids per record) holds the Log Shooting model-difference rule
# 0x3ab next to its parameter 0x3a3; which neighbouring pointer is its rule body is not settled yet (README "Map").
RULE_TABLE_PAIR = 0x5164E98
RULE_TABLE_POINTERS = {0x5164E90: 0x5AB9DF8, 0x5164EA0: 0x5AB9E20}


@needs_appfw
def test_rule_0x3ab_is_paired_with_log_shooting_in_a_pointer_table(appfw):
    data, offset, relocs = appfw
    assert struct.unpack_from("<2I", data, offset(RULE_TABLE_PAIR)) == (0x3AB, 0x3A3)
    assert {at: relocs[at] for at in RULE_TABLE_POINTERS} == RULE_TABLE_POINTERS


@needs_appfw
def test_a7iv_runs_the_exclusion_manager_wildcard_counts_at_boot(appfw):
    data, _, _ = appfw
    for symbol in (b"exclusion/exclusion_manager.cpp\0",
                   b"void exclusion::exclusion_manager::init()\0",
                   b"void exclusion::exclusion_manager::set_inh_status(exclusion::param_and_value_id_t, "
                   b"exclusion::param_and_value_id_t, bool)\0"):
        assert data.count(symbol) == 1, symbol
