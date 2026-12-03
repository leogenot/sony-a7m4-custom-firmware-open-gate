"""Open gate as a card module (plans/card-loader.md, milestone M2): the site image against stock 6.02's files.

Beta's sites were checked against v0.1.3's cpapp-b.bin, av-cam.bin and libmpr.so, which differ from stock 6.02's
(Erlla's custom firmware ships its own builds). The module runs on stock 6.02, so every file-backed site must hold its
old bytes in 6.02's files. Needs ArcaneLantern/a7iv-open-gate-test's designs and an unpacked 6.02 tree; set
OG_DESIGNS and OG_602_DEV, or keep the workspace layout (../a7iv-open-gate-test, ../unpacked).
"""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from a7m4.open_gate_module import (APPFW_SHA256, CPAPP_SHA256, DDX_DESIGNS, MODULE_DIR, NATIVE_MODE_VA,
                                   NATIVE_MODE_WORDS, ddx_fix, headers, step1_runs)
from a7m4.open_gate_sites import (_CP_IMAGE_VA, _ROOT, _STORED_RECORD, STEP1, Family, Mode, Run, SiteImage, Space,
                                  check_stock, compile_image, dmmcfg_edits)

WORKSPACE = _ROOT.parent
DESIGNS = Path(os.environ.get("OG_DESIGNS", WORKSPACE / "a7iv-open-gate-test/windows/tools/modding/designs"))
DEV = Path(os.environ.get("OG_602_DEV", WORKSPACE / "unpacked/BODYDATA-6.02/firmware.tar_unpacked/0700_part_image/dev"))
# Stock 6.02 inputs, by SHA-256; only DMMCFG.BIN is the same file in v0.1.3.
STOCK = {"cpapp-b.bin": ("nflasha8_unpacked/CPAPP-B.BIN",
                         "7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b"),
         "av-cam.bin": ("nflasha3_unpacked/av-cam.bin",
                        "d70ea2d700bc5fb7aa1bcfdb46eb5adb45e7d8ed703f2167fb7526f89d177d3f"),
         "libmpr.so": ("nflasha15_unpacked/lib/libmpr.so",
                       "1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532"),
         "DmmCfg.bin": ("nflasha8_unpacked/DMMCFG.BIN",
                        "7e7c09a3bb6922d5a1e5cfbddd29600b2fbc709264ac40bbde35b3f5ea2c54fd")}


@pytest.fixture(scope="module")
def image():
    if not DESIGNS.is_dir():
        pytest.skip("kit designs not available")
    return compile_image(DESIGNS, _STORED_RECORD)


@pytest.fixture(scope="module")
def stock():
    if not all((DEV / p).is_file() for p, _ in STOCK.values()):
        pytest.skip("no unpacked 6.02 tree")
    data = {k: (DEV / p).read_bytes() for k, (p, _) in STOCK.items()}
    for key, (_, pin) in STOCK.items():
        assert hashlib.sha256(data[key]).hexdigest() == pin, key
    return data


def test_image_carries_both_modes_for_both_families(image):
    assert {(p.mode, p.family) for p in image.presets} == {
        (Mode.UHD_32, Family.NTSC), (Mode.UHD_32, Family.PAL), (Mode.K57_32, Family.NTSC), (Mode.K57_32, Family.PAL)}


def test_every_file_backed_site_is_stock_602(image, stock):
    check_stock(image, stock)
    checked = runtime = 0
    for preset in image.presets:
        for run in preset.runs:
            n = len(run.old)
            if run.space is Space.CP:
                offset = run.addr - _CP_IMAGE_VA
                if offset >= len(stock["cpapp-b.bin"]):
                    runtime += 1           # CP RAM past the loaded image: checked on the camera before each write
                    continue
                assert stock["cpapp-b.bin"][offset:offset + n] == run.old
            elif run.space is Space.AVCAM:
                assert stock["av-cam.bin"][run.addr:run.addr + n] == run.old
            elif run.space is Space.MPR:
                assert stock["libmpr.so"][run.addr:run.addr + n] == run.old
            else:
                runtime += 1               # the stored drive-parameter record lives only in CP RAM
                continue
            checked += 1
    assert checked > 1000 and runtime < checked


def test_a_changed_602_byte_is_refused(image, stock):
    from a7m4.common import ToolError
    run = next(r for p in image.presets for r in p.runs if r.space is Space.AVCAM)
    tampered = bytearray(stock["av-cam.bin"])
    tampered[run.addr] ^= 0xff
    with pytest.raises(ToolError):
        check_stock(image, stock | {"av-cam.bin": bytes(tampered)})


def test_step1_old_values_are_in_602_dmmcfg(stock):
    """Step 1 (the taller raw write buffer) was a DMMCFG.BIN edit in beta; the M1 package keeps nflasha8 stock, so
    the module writes the same four words at their CP RAM addresses. Their file copies prove the old values."""
    if not DESIGNS.is_dir():
        pytest.skip("kit designs not available")
    edits = dmmcfg_edits(DESIGNS)
    sites = json.loads((DESIGNS / f"{STEP1}.json").read_text("utf-8"))["sites"]
    assert len(edits) == len(sites) == 4
    for edit, site in zip(edits, sites):
        assert stock["DmmCfg.bin"][edit.offset:edit.offset + len(edit.old)] == edit.old == bytes.fromhex(site["old"])
        assert int(site["ram_address"], 16) - _CP_IMAGE_VA >= len(stock["cpapp-b.bin"])


# --- The card module's generated headers (native/card-loader/modules/open_gate/) ------------------------------------

APPFW = DEV / "nflasha15_unpacked/lib/appFw.so"


def committed_image() -> bytes:
    """og_sites[] from the committed og_module.h."""
    import re
    text = (MODULE_DIR / "og_module.h").read_text("utf-8")
    body = text[text.index("og_sites["):]
    body = body[body.index("{") + 1:body.index("};")]
    return bytes(int(h, 16) for h in re.findall(r"0x([0-9a-f]{2})", body))


def test_committed_headers_regenerate_from_the_kit():
    if not DESIGNS.is_dir():
        pytest.skip("kit designs not available")
    for name, text in headers(DESIGNS).items():
        assert (MODULE_DIR / name).read_text("utf-8") == text, f"{name} is stale: rerun a7m4/open_gate_module.py"


def test_module_image_is_beta_with_step1_first_in_every_preset(image):
    module = SiteImage.decode(committed_image())
    step1 = step1_runs(DESIGNS)
    # Only the changed bytes of each word: 002da901 -> 0098f701 changes bytes 1..2, 7f050000 -> fe080000 bytes 0..1.
    assert [(r.space, r.addr, r.old, r.new) for r in step1] == [
        (Space.CP, 0x1f78709, bytes.fromhex("2da9"), bytes.fromhex("98f7")),
        (Space.CP, 0x1f7871d, bytes.fromhex("2da9"), bytes.fromhex("98f7")),
        (Space.CP, 0x1f786a0, bytes.fromhex("7f05"), bytes.fromhex("fe08")),
        (Space.CP, 0x1f786b4, bytes.fromhex("7f05"), bytes.fromhex("fe08"))]
    assert [(p.mode, p.family) for p in module.presets] == [(p.mode, p.family) for p in image.presets]
    for ours, beta in zip(module.presets, image.presets):
        assert ours.runs == tuple(step1) + beta.runs


def test_module_image_sites_are_stock_602(stock):
    module = SiteImage.decode(committed_image())
    check_stock(module, stock)
    for run in step1_runs(DESIGNS):     # step 1 is CP RAM past the image: checked on the camera before the write
        assert run.addr - _CP_IMAGE_VA >= len(stock["cpapp-b.bin"])


def test_ddx_fix_is_the_kit_designs_cave_first_then_the_commit_word():
    """ArcaneLantern's ddxbase_a7iv_v1 (kit 473a684, Issue #18): 39 cave words, then the one commit word."""
    if not DESIGNS.is_dir():
        pytest.skip("kit designs not available")
    sites, guards = ddx_fix(DESIGNS)
    designs = [json.loads((DESIGNS / f"{name}.json").read_text("utf-8")) for name in DDX_DESIGNS]
    assert [d["cpapp_sha256"] for d in designs] == [CPAPP_SHA256] * 2
    assert sites == tuple(Run(Space.CP, int(s["ram_address"], 16), bytes.fromhex(s["old"]), bytes.fromhex(s["new"]))
                          for d in designs for s in d["sites"])
    assert len(sites) == 40 and [r.addr for r in sites[:39]] == list(range(0xb10f40, 0xb10fdc, 4))
    assert all(r.old == bytes(4) and r.new != bytes(4) for r in sites[:39])
    assert sites[-1] == Run(Space.CP, 0x7d9ea4, bytes.fromhex("2b46fff7"), bytes.fromhex("37f34cb8"))
    assert [a for a, _ in guards] == [0xb10f30, 0xb10fdc, 0x7d9e94, 0x7d9ea8]
    assert guards[0][1] == guards[1][1] == bytes(16)


def test_ddx_fix_refuses_a_design_that_is_not_the_pinned_one(tmp_path):
    if not DESIGNS.is_dir():
        pytest.skip("kit designs not available")
    from a7m4.common import ToolError
    for name in DDX_DESIGNS:
        shutil.copy(DESIGNS / f"{name}.json", tmp_path)
    commit = tmp_path / "ddxbase_a7iv_commit_v1.json"
    commit.write_text(commit.read_text("utf-8").replace("37f34cb8", "37f34cb9"), "utf-8")
    with pytest.raises(ToolError) as error:
        ddx_fix(tmp_path)
    assert error.value.code == "OG_DESIGN"


def test_ddx_fix_old_values_and_guards_are_stock_602_and_no_open_gate_site_shares_a_byte(stock):
    """The module checks these on the camera before any write; here they must be stock 6.02 CPAPP-B.BIN's, the file
    both designs name, and open gate's own sites must leave every one of them alone."""
    if not DESIGNS.is_dir():
        pytest.skip("kit designs not available")
    cp = stock["cpapp-b.bin"]
    assert hashlib.sha256(cp).hexdigest() == CPAPP_SHA256
    sites, guards = ddx_fix(DESIGNS)
    spans = [(r.addr, r.old) for r in sites] + list(guards)
    for addr, old in spans:
        assert addr - _CP_IMAGE_VA + len(old) <= len(cp) and cp[addr - _CP_IMAGE_VA:][:len(old)] == old, hex(addr)
    taken = {a + i for a, old in spans for i in range(len(old))}
    module = SiteImage.decode(committed_image())
    assert not [r for p in module.presets for r in p.runs
                if r.space is Space.CP and taken & set(range(r.addr, r.addr + len(r.old)))]


def test_native_mode_guard_is_stock_602_appfw():
    """The module calls native_mode() only when its five instructions read back as these; they are stock 6.02's."""
    if not APPFW.is_file():
        pytest.skip("no unpacked 6.02 appFw.so")
    from elftools.elf.elffile import ELFFile
    data = APPFW.read_bytes()
    assert hashlib.sha256(data).hexdigest() == APPFW_SHA256 == json.loads(
        (_ROOT / "native/card-loader/layout.json").read_text("utf-8"))["appfw"]["input_sha256"]
    import io
    seg = next(s for s in ELFFile(io.BytesIO(data)).iter_segments()
               if s["p_type"] == "PT_LOAD" and s["p_vaddr"] <= NATIVE_MODE_VA < s["p_vaddr"] + s["p_filesz"])
    offset = NATIVE_MODE_VA - seg["p_vaddr"] + seg["p_offset"]
    assert data[offset:offset + len(NATIVE_MODE_WORDS)] == NATIVE_MODE_WORDS
    assert NATIVE_MODE_WORDS.endswith(bytes.fromhex("c0035fd6"))       # ret: a leaf that returns the dial pointer


# --- Host simulation (Check 3): open_gate.c with beta's og_mem.c and og_reconcile.c over fake camera memory --------

EMU_SRC = _ROOT / "tests/native/open_gate_emu.c"
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang")
RECORD = json.loads(_STORED_RECORD.read_text("utf-8"))
FAMILY_INDEX = {Family.NTSC: 0, Family.PAL: 1}
RETRY_MS, WINDOW_MS = 20, 200
CHAIN = (0x12b9cc0, 0x1d00000, 0x1d02000)   # the record root, and the region the emu's chain and records use


@pytest.fixture(scope="module")
def emu(tmp_path_factory):
    if not CC:
        pytest.skip("no C compiler")
    out = tmp_path_factory.mktemp("open_gate_emu") / "emu"
    done = subprocess.run([CC, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                           "-fno-sanitize-recover=all", "-DOGM_EMU", f"-DOGM_RETRY_MS={RETRY_MS}u",
                           f"-DOGM_WINDOW_MS={WINDOW_MS}u", "-I", str(_ROOT / "native/card-loader"),
                           "-I", str(MODULE_DIR), str(EMU_SRC), "-o", str(out)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return out


@pytest.fixture(scope="module")
def module():
    return SiteImage.decode(committed_image())


def _simulate(emu, module, stock, family, extra):
    cp_bytes = len(stock["cpapp-b.bin"])
    lines = [f"cp {DEV / STOCK['cpapp-b.bin'][0]}", f"avcam {DEV / STOCK['av-cam.bin'][0]}",
             f"mpr {DEV / STOCK['libmpr.so'][0]}"]
    for preset in module.presets:                # runtime-only CP sites hold their stock bytes, as on the camera
        for run in preset.runs:
            if run.space is Space.CP and run.addr - _CP_IMAGE_VA >= cp_bytes:
                assert not CHAIN[1] <= run.addr < CHAIN[2] and not CHAIN[0] <= run.addr < CHAIN[0] + 0x40
                lines.append(f"seed {run.addr:#x} {run.old.hex()}")
    stored = RECORD["families"][family.value]
    for offset, byte in zip(stored["offsets_in_record"], bytes.fromhex(stored["old"])):
        lines.append(f"record {FAMILY_INDEX[family]} {offset} {byte:02x}")
    done = subprocess.run([str(emu)], input="\n".join([*lines, *extra, "run"]) + "\n", capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    out = {"log": [], "writes": [], "diffs": {}, "calls": None, "records": None, "fuse": [], "order": []}
    for line in done.stdout.splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "log":
            out["log"].append(rest)
        elif kind == "fuse":
            out["fuse"].append(rest)
            out["order"].append(rest)                    # fuse states and writes, in the order they happened
        elif kind == "w":
            space, addr, n = rest.split()
            out["writes"].append((space, int(addr, 16), int(n)))
            out["order"].append("w")
        elif kind == "d":
            space, addr, byte = rest.split()
            out["diffs"][(space, int(addr, 16))] = int(byte, 16)
        elif kind == "calls":
            out["calls"] = int(rest)
        elif kind == "records":
            out["records"] = [int(a, 16) for a in rest.split()]
    assert out["log"] and out["log"][-1].startswith("result="), done.stdout[-3000:]
    return out


def _expected(module, mode, family, records):
    """The target preset's runs in order: CP and stored-record runs as whole 64-byte DMA lines, libmpr runs as one
    write each (av-cam.bin is a mapping: no write call, only the bytes); every changed byte at its new value."""
    preset = next(p for p in module.presets if p.mode is mode and p.family is family)
    writes, diffs = [], {}
    for run in preset.runs:
        if run.space in (Space.CP, Space.CP_DRIVE_RECORD):
            space, addr = "cp", run.addr if run.space is Space.CP else records[FAMILY_INDEX[family]] + run.addr
            lo, hi = addr & ~63, (addr + len(run.old) + 63) & ~63
            writes.append(("cp", lo, hi - lo))
        else:
            space, addr = ("mpr" if run.space is Space.MPR else "avcam"), run.addr
            if run.space is Space.MPR:
                writes.append(("mpr", addr, len(run.old)))
        diffs.update({(space, addr + i): new for i, (old, new) in enumerate(zip(run.old, run.new)) if old != new})
    return writes, diffs


@pytest.mark.parametrize("text", [None, "off", "", "garbage", "4K", "5.7K", "4k 5.7k"])
def test_emu_mode_off_absent_or_unknown_writes_nothing(emu, module, stock, text):
    out = _simulate(emu, module, stock, Family.NTSC, [] if text is None else [f"mode {text}"])
    assert out["log"][-1].startswith("result=off")
    assert out["writes"] == [] and out["diffs"] == {} and out["calls"] == 0


@pytest.mark.parametrize("mode,text", [(Mode.UHD_32, "4k"), (Mode.K57_32, "5.7k\r")])
@pytest.mark.parametrize("family", [Family.NTSC, Family.PAL])
def test_emu_applies_exactly_the_preset_in_order_step1_first(emu, module, stock, mode, text, family):
    out = _simulate(emu, module, stock, family, [f"mode {text}"])
    writes, diffs = _expected(module, mode, family, out["records"])
    assert out["log"][-1].startswith(f"result=ok mode={text.strip()} tries=1"), out["log"]
    assert out["writes"] == writes
    assert out["diffs"] == diffs
    assert out["writes"][:4] == [("cp", 0x1f78700, 64), ("cp", 0x1f78700, 64), ("cp", 0x1f78680, 64),
                                 ("cp", 0x1f78680, 64)]                       # step 1's four words come first
    assert out["calls"] == 1


def test_emu_a_foreign_site_byte_means_zero_writes(emu, module, stock):
    """The last CP site of the preset is checked before the first write, so even it blocks every write."""
    preset = next(p for p in module.presets if p.mode is Mode.K57_32 and p.family is Family.PAL)
    run = next(r for r in reversed(preset.runs) if r.space is Space.CP)
    foreign = bytes([run.old[0] ^ 0xff]) + run.old[1:]
    assert foreign not in {r.new for p in module.presets for r in p.runs if (r.space, r.addr) == (run.space, run.addr)}
    out = _simulate(emu, module, stock, Family.PAL, ["mode 5.7k", f"seed {run.addr:#x} {foreign.hex()}"])
    assert out["log"][-1].startswith("result=refused mode=5.7k after ")
    assert out["log"][-1].endswith("foreign bytes at a site, or no single family's stored record matches")
    assert out["writes"] == [] and out["diffs"] == {}                        # retried for the window, never written
    assert 3 <= out["calls"] <= WINDOW_MS // RETRY_MS + 2


def test_emu_a_non_stock_native_mode_means_no_call_and_zero_writes(emu, module, stock):
    changed = bytearray(NATIVE_MODE_WORDS)
    changed[5] ^= 0x01
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 4k", f"guard {changed.hex()}"])
    assert out["log"][-1].startswith("result=refused mode=4k: native_mode is not stock 6.02's")
    assert out["writes"] == [] and out["diffs"] == {} and out["calls"] == 0


def test_emu_foreign_bytes_that_turn_stock_later_still_apply(emu, module, stock):
    """At start-up a site may not hold its stock bytes yet; foreign bytes write nothing, so the module retries."""
    run = next(r for p in module.presets for r in p.runs if r.space is Space.CP)
    foreign = bytes([run.old[0] ^ 0xff]) + run.old[1:]
    out = _simulate(emu, module, stock, Family.PAL, ["mode 4k", f"seed {run.addr:#x} {foreign.hex()}", "heal 3"])
    writes, diffs = _expected(module, Mode.UHD_32, Family.PAL, out["records"])
    assert out["log"][-1] == "result=ok mode=4k tries=3"
    assert out["writes"] == writes and out["diffs"] == diffs


def test_emu_the_module_fuse_brackets_every_write_and_ends_clear(emu, module, stock):
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 5.7k"])
    assert out["log"][-1] == "result=ok mode=5.7k tries=1"
    assert out["fuse"] == ["armed", "clear"] and out["writes"]
    order = out["order"]                                 # armed before the first write, clear after the last
    assert order[0] == "armed" and order[-1] == "clear" and set(order[1:-1]) == {"w"}


def test_emu_an_armed_fuse_from_a_crashed_apply_means_nothing_runs(emu, module, stock):
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 4k", "fuse armed"])
    assert out["log"][-1].startswith("result=refused mode=4k: the last apply didn't finish (fuse armed)")
    assert out["writes"] == [] and out["diffs"] == {} and out["calls"] == 0 and out["fuse"] == []


def test_emu_dial_on_movie_retries_then_gives_up(emu, module, stock):
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 4k", "dial 1000000"])
    assert out["log"][-1].startswith("result=gave_up mode=4k") and out["log"][-1].endswith("dial on movie")
    assert out["writes"] == [] and out["diffs"] == {}
    assert 3 <= out["calls"] <= WINDOW_MS // RETRY_MS + 2
    assert sum("waiting" in line for line in out["log"]) == 1               # logged once, not once per try


def test_emu_dial_back_on_stills_applies_on_a_later_try(emu, module, stock):
    out = _simulate(emu, module, stock, Family.PAL, ["mode 4k", "dial 2"])
    writes, diffs = _expected(module, Mode.UHD_32, Family.PAL, out["records"])
    assert out["log"][-1] == "result=ok mode=4k tries=3"
    assert out["writes"] == writes and out["diffs"] == diffs and out["calls"] == 3


# --- ddx_fix: the opt-in dead/hot-pixel fix, after open gate's own sites and inside the module fuse ------------------

def _ddx(module, mode, family, records):
    """Open gate's writes and diffs, then the fix's: each cave word, then the commit word, as one 64-byte DMA line."""
    writes, diffs = _expected(module, mode, family, records)
    sites, _ = ddx_fix(DESIGNS)
    fix = [("cp", r.addr & ~63, 64) for r in sites]
    return writes, diffs, fix, {("cp", r.addr + i): n for r in sites for i, (o, n) in enumerate(zip(r.old, r.new))
                                if o != n}


@pytest.mark.parametrize("text", [None, "off", "", "On", "on on", "yes"])
def test_emu_ddx_fix_absent_or_not_on_writes_only_open_gate(emu, module, stock, text):
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 4k"] + ([] if text is None else [f"ddx {text}"]))
    writes, diffs = _expected(module, Mode.UHD_32, Family.NTSC, out["records"])
    assert out["log"][-1] == "result=ok mode=4k tries=1"
    assert out["writes"] == writes and out["diffs"] == diffs
    ddx = [line for line in out["log"] if line.startswith("ddx_fix=")]
    assert ddx == ([] if text is None else ['ddx_fix=off: ddx_fix does not hold "on"; the fix is not applied'])


@pytest.mark.parametrize("mode,text,family", [(Mode.UHD_32, "4k", Family.NTSC), (Mode.K57_32, "5.7k", Family.PAL)])
def test_emu_ddx_fix_on_writes_the_cave_then_the_commit_word_after_open_gate_inside_the_fuse(emu, module, stock, mode,
                                                                                            text, family):
    out = _simulate(emu, module, stock, family, [f"mode {text}", "ddx  on\r"])
    writes, diffs, fix, fix_diffs = _ddx(module, mode, family, out["records"])
    assert out["log"][-2:] == ["ddx_fix=applied: 39 cave words at 0xb10f40, then the commit word at 0x7d9ea4",
                               f"result=ok mode={text} tries=1"]
    assert out["writes"] == writes + fix and fix[-1] == ("cp", 0x7d9e80, 64)
    assert out["diffs"] == diffs | fix_diffs
    assert out["order"] == ["armed"] + ["w"] * len(writes + fix) + ["clear"]


@pytest.mark.parametrize("seed", [
    "0xb10f30 01",            # the zero guard below the cave
    "0xb10fdc 0000000001",    # the zero guard above it
    "0x7d9e94 0f",            # the stock code guard before the commit word
    "0x7d9eb7 00",            # the last byte of the stock code guard after it
    "0xb10fd8 01000000",      # the last cave word: neither stock nor fixed
    "0x7d9ea4 37f34cb9",      # the commit word: neither stock nor fixed
    "0x7d9ea4 37f34cb8",      # the commit word set while the cave is still zero
])
def test_emu_ddx_fix_a_guard_or_site_mismatch_writes_nothing_for_the_fix(emu, module, stock, seed):
    out = _simulate(emu, module, stock, Family.PAL, ["mode 4k", "ddx on", f"seed {seed}"])
    writes, diffs = _expected(module, Mode.UHD_32, Family.PAL, out["records"])
    assert out["log"][-2].startswith("ddx_fix=refused at ") and out["log"][-2].endswith("; nothing written")
    assert out["log"][-1] == "result=ok mode=4k tries=1"                 # open gate itself stays applied
    assert out["writes"] == writes and out["diffs"] == diffs


def test_emu_ddx_fix_keeps_the_cave_when_the_commit_word_cannot_go_back(emu, module, stock):
    """The commit word lands, then every DMA over its line fails: its read-back and its put-back. It may still branch to
    the cave, so the cave must keep its fixed words (zeroing it would leave b.w 0xb10f40 pointing at zeros)."""
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 4k", "ddx on", "lose 0x7d9ea4"])
    writes, diffs, fix, fixed = _ddx(module, Mode.UHD_32, Family.NTSC, out["records"])
    assert out["log"][-2] == ("ddx_fix=failed at 0x7d9ea4: a write failed and putting back failed too; cold boot "
                              "needed")
    assert out["log"][-1] == "result=ok mode=4k tries=1"
    assert out["writes"] == writes + fix                                   # nothing written after the lost commit
    assert out["diffs"] == {**diffs, **fixed}                              # cave and commit word both still fixed


def test_emu_ddx_fix_a_failing_commit_write_puts_back_the_commit_word_then_the_cave(emu, module, stock):
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 5.7k", "ddx on", "corrupt 0x7d9ea4"])
    writes, diffs, fix, _ = _ddx(module, Mode.K57_32, Family.NTSC, out["records"])
    assert out["log"][-2] == ("ddx_fix=failed at 0x7d9ea4: a write or its read-back failed; the commit word, then the "
                              "cave put back")
    assert out["log"][-1] == "result=ok mode=5.7k tries=1"
    assert out["writes"] == writes + fix + [fix[-1]] + fix[-2::-1]       # commit back first, then the cave, last first
    assert out["diffs"] == diffs                                          # the fix left no byte behind
    assert out["order"][0] == "armed" and out["order"][-1] == "clear"


def test_emu_ddx_fix_already_applied_writes_nothing_more(emu, module, stock):
    sites, _ = ddx_fix(DESIGNS)
    cave = b"".join(r.new for r in sites[:-1])
    out = _simulate(emu, module, stock, Family.NTSC, ["mode 4k", "ddx on", f"seed {sites[0].addr:#x} {cave.hex()}",
                                                      f"seed {sites[-1].addr:#x} {sites[-1].new.hex()}"])
    writes, diffs = _expected(module, Mode.UHD_32, Family.NTSC, out["records"])
    assert out["log"][-2] == "ddx_fix=already_applied: the cave and the commit word hold the fix; nothing written"
    assert out["writes"] == writes and out["diffs"] == diffs


def test_emu_ddx_fix_on_without_open_gate_applied_writes_nothing(emu, module, stock):
    for extra in (["ddx on"], ["mode 4k", "ddx on", "dial 1000000"]):
        out = _simulate(emu, module, stock, Family.NTSC, extra)
        assert out["log"][-1].startswith(("result=off", "result=gave_up"))
        assert out["writes"] == [] and out["diffs"] == {}
        assert not [line for line in out["log"] if line.startswith("ddx_fix=")]
