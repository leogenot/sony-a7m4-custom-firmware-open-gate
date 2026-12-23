"""CardPicker on a card folder in tmp_path: the tree, toggles, options, retry tokens and the staged loader."""
import hashlib
import re

import pytest

from a7m4.card import CardError, CardPicker, ReleaseAsset, ReleaseAssets
from card_modules import module_bytes

LOADER_TXT = ("model=a7m4\nfirmware=6.02\nabi=3\nloader_revision=1\napi_size=88\nfeatures=0x000000df\n"
              "version=0.1\ndrive=B\n")


@pytest.fixture
def releases(tmp_path):
    folder = tmp_path / "release"
    folder.mkdir()
    dat = folder / "BODYDATA.DAT"
    dat.write_bytes(b"loader update " * 100)
    sha = hashlib.sha256(dat.read_bytes()).hexdigest()
    return ReleaseAssets({"0.1": ReleaseAsset(dat, "0.1", sha, 3, 1)})


@pytest.fixture
def card(tmp_path):
    root = tmp_path / "card"
    (root / "DCIM").mkdir(parents=True)
    return root


@pytest.fixture
def picker(card, releases):
    return CardPicker(card, releases)


def put(card, relative, data):
    path = card / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def only(view):
    (module,) = view.modules
    return module


def test_fresh_card_has_no_modules_and_prepare_creates_the_tree(picker, card):
    view = picker.inspect()
    assert (view.modules, view.loader, view.staged_update, view.disabled) == ((), None, None, False)
    picker.prepare()
    picker.prepare()  # idempotent
    assert (card / "pilot").is_dir() and (card / "pilot" / "off").is_dir()


def test_inspect_reads_modules_loader_options_and_logs(picker, card):
    put(card, "pilot/sample.so", module_bytes())
    put(card, "pilot/off/other.so", module_bytes(id="other"))
    put(card, "pilot/._sample.so", b"macOS resource fork")
    put(card, "pilot/notes.txt", b"ignored")
    put(card, "pilot/loader.txt", LOADER_TXT.replace("\n", "\r\n"))
    put(card, "pilot/disable", b"")
    put(card, "pilot/modules/sample/config.txt", "mode=5.7k\n")
    put(card, "pilot/modules/sample/module.log", "boot\nresult=ok sites=31\nidle\n")
    view = picker.inspect()
    assert [m.id for m in view.modules] == ["other", "sample"]
    other, sample = view.modules
    assert (other.enabled, sample.enabled) == (False, True)
    assert sample.metadata.name == "Sample feature" and sample.problem is None
    assert sample.options == {"hs10bit": "on", "mode": "5.7k", "delay": "2"}
    assert other.options == {"hs10bit": "on", "mode": "off", "delay": "2"}
    assert sample.compatibility == "compatible" and sample.quarantine == "none"
    assert sample.last_result == "result=ok sites=31" and other.last_result is None
    assert view.loader.features == 0xdf and view.loader.drive == "B" and view.disabled


def test_uppercase_fat_names_are_matched_lowercased(picker, card):
    put(card, "pilot/SAMPLE.SO", module_bytes())
    assert only(picker.inspect()).id == "sample"


@pytest.mark.parametrize("loader_txt, expected", [
    (None, "unknown"),
    (LOADER_TXT, "compatible"),
    (LOADER_TXT.replace("abi=3", "abi=4"), "incompatible"),
    (LOADER_TXT.replace("features=0x000000df", "features=0x00000004"), "incompatible"),
    (LOADER_TXT.replace("api_size=88", "api_size=80"), "incompatible"),
    (LOADER_TXT.replace("firmware=6.02", "firmware=7.00"), "incompatible"),
    ("garbage", "unknown"),
])
def test_compatibility_against_loader_txt(picker, card, loader_txt, expected):
    put(card, "pilot/sample.so", module_bytes())
    if loader_txt is not None:
        put(card, "pilot/loader.txt", loader_txt)
    assert only(picker.inspect()).compatibility == expected


def test_broken_and_mismatched_modules_report_a_problem(picker, card):
    put(card, "pilot/off/broken.so", b"\x7fELF not really")
    put(card, "pilot/off/named.so", module_bytes(id="sample"))
    broken, named = picker.inspect().modules
    assert broken.metadata is None and "metadata is unreadable" in broken.problem
    assert named.problem == "its metadata says it is sample"
    for module in ("broken", "named"):
        with pytest.raises(CardError) as caught:
            picker.set_enabled(module, True)
        assert caught.value.code == "BROKEN"


def test_set_enabled_moves_between_pilot_and_off_keeping_data(picker, card):
    put(card, "pilot/sample.so", module_bytes())
    put(card, "pilot/modules/sample/config.txt", "mode=4k\n")
    view = picker.set_enabled("sample", False)
    assert not (card / "pilot/sample.so").exists() and (card / "pilot/off/sample.so").exists()
    assert only(view).enabled is False and only(view).options["mode"] == "4k"
    view = picker.set_enabled("sample", True)
    assert (card / "pilot/sample.so").exists() and not (card / "pilot/off/sample.so").exists()
    assert only(view).enabled is True
    assert picker.set_enabled("sample", True) == view


def test_set_enabled_refuses_incompatible_unknown_and_too_many(picker, card):
    put(card, "pilot/loader.txt", LOADER_TXT.replace("abi=3", "abi=4"))
    put(card, "pilot/off/sample.so", module_bytes())
    for module, code in (("sample", "INCOMPATIBLE"), ("missing", "UNKNOWN_MODULE")):
        with pytest.raises(CardError) as caught:
            picker.set_enabled(module, True)
        assert caught.value.code == code
    assert picker.set_enabled("sample", False).modules[0].enabled is False  # off always works
    (card / "pilot/loader.txt").unlink()
    for n in range(16):
        put(card, f"pilot/m{n:02}.so", module_bytes(id=f"m{n:02}"))
    with pytest.raises(CardError) as caught:
        picker.set_enabled("sample", True)
    assert caught.value.code == "TOO_MANY"
    (card / "pilot/m15.so").rename(card / "pilot/Not An Id.so")  # the loader skips it, so it takes no slot
    assert picker.set_enabled("sample", True).modules[-1].enabled


def test_turning_on_refuses_more_than_8_mib_in_total(picker, card, tmp_path):
    two_mib = 2 * 1024 * 1024
    for name in ("a", "b", "c"):
        put(card, f"pilot/{name}.so", b"\0" * two_mib)  # the loader counts a module's bytes before reading its meta
    put(card, "pilot/huge.so", b"\0" * (two_mib + 1))   # over 2 MiB: skipped before it counts towards the total
    put(card, "pilot/off/sample.so", module_bytes())
    assert picker.set_enabled("sample", True)
    source = tmp_path / "d.so"
    source.write_bytes(module_bytes(id="d").ljust(two_mib, b"\0"))
    with pytest.raises(CardError) as caught:
        picker.add_module(source, enabled=True)
    assert caught.value.code == "TOO_BIG_IN_TOTAL"
    picker.add_module(source, enabled=False)
    with pytest.raises(CardError) as caught:
        picker.set_enabled("d", True)
    assert caught.value.code == "TOO_BIG_IN_TOTAL"
    picker.set_enabled("sample", False)
    assert picker.set_enabled("d", True)                    # exactly 8 MiB fits
    assert picker.add_module(source, enabled=True)          # replacing d doesn't count its old copy


def test_save_options_writes_config_txt_in_schema_order(picker, card):
    put(card, "pilot/sample.so", module_bytes())
    view = picker.save_options("sample", {"delay": "7", "mode": "4k"})
    config = card / "pilot/modules/sample/config.txt"
    assert config.read_bytes() == b"hs10bit=on\nmode=4k\ndelay=7\n"
    assert len(config.read_bytes()) <= 1024 and re.fullmatch(rb"([a-z0-9_]+=[A-Za-z0-9._-]+\n)+", config.read_bytes())
    assert only(view).options == {"hs10bit": "on", "mode": "4k", "delay": "7"}
    picker.save_options("sample", {"hs10bit": "off"})
    assert config.read_bytes() == b"hs10bit=off\nmode=4k\ndelay=7\n"
    assert not list((card / "pilot/modules/sample").glob("*.tmp"))
    assert only(picker.inspect()).enabled  # saving options never toggles the module


@pytest.mark.parametrize("values", [{"mode": "6k"}, {"delay": "11"}, {"colour": "on"}, {"mode": "4k\nx=1"}])
def test_save_options_refuses_values_outside_the_schema(picker, card, values):
    put(card, "pilot/sample.so", module_bytes())
    with pytest.raises(CardError) as caught:
        picker.save_options("sample", values)
    assert caught.value.code == "INVALID_OPTION"
    assert not (card / "pilot/modules/sample/config.txt").exists()


@pytest.mark.parametrize("config", ["mode=6k\n", "mode=4k\nmode=4k\n", "colour=on\n", "mode 4k\n", "x" * 1100,
                                    "mode=4k\n\xff"],
                         ids=["bad-value", "duplicate", "unknown-key", "no-equals", "over-1kib", "not-ascii"])
def test_invalid_config_txt_shows_the_defaults(picker, card, config):
    put(card, "pilot/sample.so", module_bytes())
    put(card, "pilot/modules/sample/config.txt", config.encode("latin-1"))
    assert only(picker.inspect()).options == {"hs10bit": "on", "mode": "off", "delay": "2"}


FUSE = "PILOT_FUSE state={} retry={} so=0123456789abcdef\n"


@pytest.mark.parametrize("records, token, expected", [
    ([], None, "none"),
    [[("ARMED", "-"), ("COMPLETE", "-")], None, "none"],
    [[("ARMED", "-")], None, "tripped"],
    [[("ARMED", "-"), ("TRIPPED", "-")], None, "tripped"],
    [[("TRIPPED", "-")], "00112233445566aa", "retry-pending"],
    [[("TRIPPED", "00112233445566aa")], "00112233445566aa", "tripped"],
    [[("TRIPPED", "-"), ("RETRY", "00112233445566aa")], "00112233445566aa", "none"],
])
def test_quarantine_follows_the_latest_fuse_record(picker, card, records, token, expected):
    put(card, "pilot/sample.so", module_bytes())
    if records:
        put(card, "pilot/state/sample/fuse.log", "".join(FUSE.format(*r) for r in records))
    if token:
        put(card, "pilot/state/sample/retry", token)
    assert only(picker.inspect()).quarantine == expected


@pytest.mark.parametrize("log", [
    FUSE.format("COMPLETE", "-") + "PILOT_FUSE garbage\n",
    FUSE.format("ARMED", "-") + FUSE.format("COMPLETE", "-").rstrip("\n"),   # torn append: the loader skips it
    FUSE.format("COMPLETE", "-") + "\n",                                      # blank latest line
    FUSE.format("COMPLETE", "xyz"),                                           # retry is "-" or 16 hex digits
], ids=["garbage", "torn", "blank", "bad-retry"])
def test_unreadable_fuse_record_counts_as_tripped(picker, card, log):
    put(card, "pilot/sample.so", module_bytes())
    put(card, "pilot/state/sample/fuse.log", log)
    assert only(picker.inspect()).quarantine == "tripped"


def test_crlf_fuse_record_is_read(picker, card):
    put(card, "pilot/sample.so", module_bytes())
    put(card, "pilot/state/sample/fuse.log", FUSE.format("COMPLETE", "-").replace("\n", "\r\n"))
    assert only(picker.inspect()).quarantine == "none"


def test_retry_writes_a_fresh_16_hex_token(picker, card):
    put(card, "pilot/off/sample.so", module_bytes())
    put(card, "pilot/state/sample/fuse.log", FUSE.format("TRIPPED", "-"))
    view = picker.retry("sample")
    first = (card / "pilot/state/sample/retry").read_text()
    assert re.fullmatch(r"[0-9a-f]{16}", first) and only(view).quarantine == "retry-pending"
    picker.retry("sample")
    assert (card / "pilot/state/sample/retry").read_text() != first
    assert only(picker.inspect()).enabled is False  # a retry never turns a module on


def test_add_module_copies_a_module_on_or_off(picker, card, tmp_path):
    picker.prepare()
    source = tmp_path / "sample.so"
    source.write_bytes(module_bytes())
    view = picker.add_module(source, enabled=False)
    assert (card / "pilot/off/sample.so").read_bytes() == source.read_bytes()
    assert only(view).enabled is False
    view = picker.add_module(source, enabled=True)  # replaces, and moves it on
    assert (card / "pilot/sample.so").exists() and not (card / "pilot/off/sample.so").exists()
    assert only(view).enabled is True


def test_add_module_replaces_an_uppercase_fat_copy(picker, card, tmp_path):
    put(card, "pilot/SAMPLE.SO", b"old")
    source = tmp_path / "sample.so"
    source.write_bytes(module_bytes())
    view = picker.add_module(source, enabled=True)
    assert only(view).metadata is not None and only(view).problem is None


@pytest.mark.parametrize("name, data, code", [
    ("sample.so", b"not a module", "BAD_MODULE"),
    ("renamed.so", module_bytes(), "BAD_MODULE"),
    ("sample.so", module_bytes(abi=4), "INCOMPATIBLE"),
    ("sample.so", module_bytes(needs=1 << 5), "INCOMPATIBLE"),
    ("sample.so", module_bytes() + b"\0" * (2 * 1024 * 1024), "MODULE_TOO_BIG"),
], ids=["not-elf", "misnamed", "abi-4", "unknown-feature", "over-2mib"])  # bytes ids overflow Windows' environment
def test_add_module_refuses_bad_or_mismatched_files(picker, card, tmp_path, name, data, code):
    put(card, "pilot/loader.txt", LOADER_TXT)
    source = tmp_path / name
    source.write_bytes(data)
    with pytest.raises(CardError) as caught:
        picker.add_module(source, enabled=False)
    assert caught.value.code == code
    assert not list((card / "pilot").rglob("*.so"))


def test_add_module_needs_a_prepared_card(picker, tmp_path):
    source = tmp_path / "sample.so"
    source.write_bytes(module_bytes())
    with pytest.raises(CardError) as caught:
        picker.add_module(source, enabled=True)
    assert caught.value.code == "NOT_PREPARED"


def test_stage_loader_copies_bodydata_to_the_card_root(picker, card, releases):
    picker.prepare()
    view = picker.stage_loader("0.1")
    asset = releases.loaders["0.1"]
    assert (card / "BODYDATA.DAT").read_bytes() == asset.path.read_bytes()
    assert (card / "pilot/update.txt").read_text() == f"version=0.1\nsha256={asset.sha256}\nabi=3\nloader_revision=1\n"
    assert (view.staged_update.version, view.staged_update.sha256) == ("0.1", asset.sha256)
    assert picker.stage_loader("0.1") == view  # the same file again is fine


def test_stage_loader_replaces_a_different_bodydata_only_when_asked(picker, card, releases):
    picker.prepare()
    put(card, "BODYDATA.DAT", b"someone else's update")
    with pytest.raises(CardError) as caught:
        picker.stage_loader("0.1")
    assert caught.value.code == "UPDATE_EXISTS"
    assert (card / "BODYDATA.DAT").read_bytes() == b"someone else's update"
    picker.stage_loader("0.1", replace=True)
    assert (card / "BODYDATA.DAT").read_bytes() == releases.loaders["0.1"].path.read_bytes()


def test_stage_loader_refuses_unknown_and_tampered_releases(picker, card, releases):
    picker.prepare()
    with pytest.raises(CardError) as caught:
        picker.stage_loader("9.9")
    assert caught.value.code == "UNKNOWN_RELEASE"
    releases.loaders["0.1"].path.write_bytes(b"tampered")
    with pytest.raises(CardError) as caught:
        picker.stage_loader("0.1")
    assert caught.value.code == "BAD_RELEASE"
    assert not (card / "BODYDATA.DAT").exists()


def test_a_replaced_or_removed_card_is_refused(picker, card, tmp_path):
    card.rename(tmp_path / "elsewhere")
    with pytest.raises(CardError) as caught:
        picker.inspect()
    assert caught.value.code == "CARD_CHANGED"
    card.mkdir()  # a new folder at the same path is a different card
    with pytest.raises(CardError) as caught:
        picker.prepare()
    assert caught.value.code == "CARD_CHANGED"


def test_choosing_a_missing_folder_fails(tmp_path, releases):
    with pytest.raises(CardError) as caught:
        CardPicker(tmp_path / "nothing", releases)
    assert caught.value.code == "NO_CARD"
