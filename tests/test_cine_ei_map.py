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


# The generated model-difference registry (0x51600d0..0x54a61e0, 214545 records of 16 bytes: a relocated body
# pointer at +0, the rule id at +8, the target parameter id at +12). The record at 0x5164e90 is Log Shooting's rule:
# body 0x5ab9df8, rule 0x3ab, parameter 0x3a3 (README "Premise (part 3)"). Record +0 is the record's OWN body.
RULE_TABLE_PAIR = 0x5164E98
RULE_TABLE_POINTERS = {0x5164E90: 0x5AB9DF8, 0x5164EA0: 0x5AB9E20}


@needs_appfw
def test_rule_0x3ab_is_paired_with_log_shooting_in_a_pointer_table(appfw):
    data, offset, relocs = appfw
    assert struct.unpack_from("<2I", data, offset(RULE_TABLE_PAIR)) == (0x3AB, 0x3A3)
    assert {at: relocs[at] for at in RULE_TABLE_POINTERS} == RULE_TABLE_POINTERS


# Premise (part 3): the record layout is now settled. Record 0x5164e90 = {body=0x5ab9df8, rule=0x3ab, param=0x3a3};
# the body at 0x5ab9df8 is a {begin, end} range of 16-byte condition records (data in the file). "LS excluded" is not
# a flippable flag in these bytes -- it is realised only as a boot-time .bss counter increment (see the test below).
RULE_0X3AB_RECORD = 0x5164E90
RULE_0X3AB_BODY = 0x5AB9DF8
RULE_0X3AB_BODY_BEGIN = 0x51C7A10
RULE_0X3AB_BODY_END = 0x51D9720


@needs_appfw
def test_rule_0x3ab_body_is_a_condition_array_range(appfw):
    data, offset, relocs = appfw
    assert relocs[RULE_0X3AB_RECORD] == RULE_0X3AB_BODY  # record +0 is its own body pointer
    assert struct.unpack_from("<2I", data, offset(RULE_0X3AB_RECORD + 8)) == (0x3AB, 0x3A3)
    assert relocs[RULE_0X3AB_BODY] == RULE_0X3AB_BODY_BEGIN      # body +0 = begin
    assert relocs[RULE_0X3AB_BODY + 8] == RULE_0X3AB_BODY_END    # body +8 = end
    assert (RULE_0X3AB_BODY_END - RULE_0X3AB_BODY_BEGIN) % 16 == 0  # array of 16-byte condition records


def _adrp_target(word, pc):
    """Resolve an AArch64 ADRP instruction word at address pc to the page it computes."""
    immlo = (word >> 29) & 3
    immhi = (word >> 5) & 0x7FFFF
    imm = (immhi << 2) | immlo
    if imm & (1 << 20):
        imm -= 1 << 21
    return (pc & ~0xFFF) + (imm << 12)


# The decisive premise proof. exclusion::exclusion_manager::set_inh_status (0x24d0514) does not re-read the rule
# rows: it maintains a per-(param,value) inhibit COUNTER in .bss at 0x7f90128 (adrp x19,<page> @0x24d052c ;
# add x19,x19,#0x128 @0x24d0538). inhibit=true => ++counter (0x24d053c ldr / 0x24d0540 add #1 / 0x24d0548 str);
# clear => --counter (0x24d0578 sub #1) then tbz w2,#31 (0x24d0580): a negative result trips the underflow assert
# at exclusion/exclusion_manager.cpp:1816 (mov w1,#0x718 @0x24d0594). This is the A7 IV twin of Wildcard's a6700
# exclusion_manager.cpp:1599 guard. The LS class exclusion is applied to this counter once, when the model is
# established at boot; queries read the live .bss counter, never the file rule rows. So a card module running after
# the card mounts cannot lift the gate with data patches -- the only in-RAM path is writing the live counter, which
# has no stock bytes to check (README "Premise (part 3)", plans/card-loader.decisions.tsv).
SET_INH_STATUS = 0x24D0514
INH_COUNTER_ADRP = (0x24D052C, 0x9002D613)  # adrp x19, 0x7f90000
INH_COUNTER_ADD = (0x24D0538, 0x9104A273)   # add x19, x19, #0x128
INH_COUNTER_BASE = 0x7F90128
INH_INC_WORDS = {0x24D053C: 0xB8747A63, 0x24D0540: 0x11000463, 0x24D0548: 0xB8347A63}
INH_DEC_WORDS = {0x24D0578: 0x51000442, 0x24D0580: 0x36F800E2}
INH_UNDERFLOW_NAME = (0x24D058C, 0x91286042)  # add x2, x2, #0xa18  -> "...set_inh_status(...)" at 0x4388a18
INH_UNDERFLOW_FILE = (0x24D0590, 0x9125E000)  # add x0, x0, #0x978  -> "exclusion_manager.cpp" at 0x4388978
INH_UNDERFLOW_LINE = (0x24D0594, 0x5280E301)  # mov w1, #0x718 = line 1816
EXCLUSION_CPP_UNDERFLOW_LINE = 1816


@needs_appfw
def test_the_ls_gate_is_a_bss_inhibit_counter_not_file_data(appfw):
    data, offset, relocs = appfw

    def word(va):
        return struct.unpack_from("<I", data, offset(va))[0]

    # The counter-array base is computed in-code as 0x7f90000 + 0x128.
    assert word(INH_COUNTER_ADRP[0]) == INH_COUNTER_ADRP[1]
    assert word(INH_COUNTER_ADD[0]) == INH_COUNTER_ADD[1]
    add_imm = (INH_COUNTER_ADD[1] >> 10) & 0xFFF
    assert _adrp_target(INH_COUNTER_ADRP[1], INH_COUNTER_ADRP[0]) + add_imm == INH_COUNTER_BASE

    # The increment (inhibit) and decrement (clear + underflow guard) instruction words are exactly these.
    for va, expected in {**INH_INC_WORDS, **INH_DEC_WORDS}.items():
        assert word(va) == expected, hex(va)

    # The underflow assert carries line 1816 and the two exclusion_manager.cpp strings.
    assert word(INH_UNDERFLOW_NAME[0]) == INH_UNDERFLOW_NAME[1]
    assert word(INH_UNDERFLOW_FILE[0]) == INH_UNDERFLOW_FILE[1]
    assert word(INH_UNDERFLOW_LINE[0]) == INH_UNDERFLOW_LINE[1]
    assert ((INH_UNDERFLOW_LINE[1] >> 5) & 0xFFFF) == EXCLUSION_CPP_UNDERFLOW_LINE

    # The counter array lives in .bss: a PT_LOAD covers it in memsz but not in filesz, so it has no stock bytes.
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phnum, = struct.unpack_from("<H", data, 0x38)
    loads = [struct.unpack_from("<IIQQQQQQ", data, phoff + i * 56) for i in range(phnum)]
    loads = [p for p in loads if p[0] == PT_LOAD]
    assert any(p[3] + p[5] <= INH_COUNTER_BASE < p[3] + p[6] for p in loads)  # [vaddr+filesz, vaddr+memsz)
    with pytest.raises(AssertionError):
        offset(INH_COUNTER_BASE)  # no file backing: the fixture's offset() cannot map a .bss address


@needs_appfw
def test_a7iv_runs_the_exclusion_manager_wildcard_counts_at_boot(appfw):
    data, _, _ = appfw
    for symbol in (b"exclusion/exclusion_manager.cpp\0",
                   b"void exclusion::exclusion_manager::init()\0",
                   b"void exclusion::exclusion_manager::set_inh_status(exclusion::param_and_value_id_t, "
                   b"exclusion::param_and_value_id_t, bool)\0"):
        assert data.count(symbol) == 1, symbol
