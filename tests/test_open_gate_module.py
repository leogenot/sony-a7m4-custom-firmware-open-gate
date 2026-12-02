"""Open gate as a card module (plans/card-loader.md, milestone M2): the site image against stock 6.02's files.

Beta's sites were checked against v0.1.3's cpapp-b.bin, av-cam.bin and libmpr.so, which differ from stock 6.02's
(Erlla's custom firmware ships its own builds). The module runs on stock 6.02, so every file-backed site must hold its
old bytes in 6.02's files. Needs ArcaneLantern/a7iv-open-gate-test's designs and an unpacked 6.02 tree; set
OG_DESIGNS and OG_602_DEV, or keep the workspace layout (../a7iv-open-gate-test, ../unpacked).
"""
import hashlib
import json
import os
from pathlib import Path

import pytest

from a7m4.open_gate_module import (APPFW_SHA256, MODULE_DIR, NATIVE_MODE_VA, NATIVE_MODE_WORDS, headers,
                                   step1_runs)
from a7m4.open_gate_sites import (_CP_IMAGE_VA, _ROOT, _STORED_RECORD, STEP1, Family, Mode, SiteImage, Space,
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
