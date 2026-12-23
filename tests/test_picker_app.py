"""The picker's Bridge without a window: it serves the page JSON state and maps calls onto CardPicker."""
import hashlib
import json
import sys
import types

import pytest

from card_modules import module_bytes
from picker.app import Bridge, bundle_dir, load_bundle


@pytest.fixture
def bundle(tmp_path):
    modules = tmp_path / "modules"
    modules.mkdir()
    (modules / "sample.so").write_bytes(module_bytes())
    (modules / "junk.so").write_bytes(b"not a module")
    release = tmp_path / "releases" / "0.1"
    release.mkdir(parents=True)
    (release / "BODYDATA.DAT").write_bytes(b"update")
    sha = hashlib.sha256(b"update").hexdigest()
    (release / "release.txt").write_text(f"version=0.1\nsha256={sha}\nabi=3\nloader_revision=1\n")
    return load_bundle(bundle_dir(), modules, tmp_path / "releases")


@pytest.fixture
def card(tmp_path):
    root = tmp_path / "card"
    root.mkdir()
    return root


def test_bundle_lists_valid_modules_releases_and_the_catalog(bundle):
    assert list(bundle.modules) == ["sample"]
    assert list(bundle.releases.loaders) == ["0.1"]
    assert {entry["status"] for entry in bundle.catalog} == {"planned", "needs CP helper", "needs encoder helper",
                                                             "flash only", "needs research"}


def test_state_without_a_card_asks_for_one(bundle):
    bridge = Bridge(bundle)
    state = bridge.state()
    assert state["ok"] and state["card"] is None and state["releases"] == ["0.1"]
    assert [meta["id"] for meta in state["bundled"]] == ["sample"]
    refused = bridge.prepare()
    assert not refused["ok"] and refused["error"]["code"] == "NO_CARD"
    json.dumps(refused)


def test_page_flow_prepare_add_options_and_stage(bundle, card):
    bridge = Bridge(bundle)
    bridge._open(card)
    assert bridge.prepare()["ok"]
    state = bridge.add_module("sample", True)
    assert state["ok"] and state["card"]["modules"][0]["enabled"] is True
    state = bridge.save_options("sample", {"mode": "4k"})
    assert state["card"]["modules"][0]["options"]["mode"] == "4k"
    assert (card / "pilot/modules/sample/config.txt").read_text().splitlines()[1] == "mode=4k"
    state = bridge.set_enabled("sample", False)
    assert (card / "pilot/off/sample.so").exists() and not state["card"]["modules"][0]["enabled"]
    state = bridge.stage_loader("0.1")
    assert state["ok"] and state["card"]["staged_update"]["version"] == "0.1"
    assert state["card"]["root"] == str(card) and "size" in state["card"]
    json.dumps(state)


@pytest.mark.parametrize("call, args, code", [
    ("add_module", ("missing", True), "UNKNOWN_MODULE"),
    ("set_enabled", ("missing", True), "UNKNOWN_MODULE"),
    ("save_options", ("sample", ["mode"]), "INVALID_OPTION"),
    ("stage_loader", ("9.9",), "UNKNOWN_RELEASE"),
])
def test_refusals_come_back_as_errors_with_the_state(bundle, card, call, args, code):
    bridge = Bridge(bundle)
    bridge._open(card)
    bridge.prepare()
    bridge.add_module("sample", False)
    reply = getattr(bridge, call)(*args)
    assert not reply["ok"] and reply["error"]["code"] == code and reply["card"] is not None


def test_a_removed_card_drops_back_to_choose_card(bundle, card, tmp_path):
    bridge = Bridge(bundle)
    bridge._open(card)
    card.rename(tmp_path / "gone")
    reply = bridge.prepare()
    assert reply["error"]["code"] == "CARD_CHANGED" and reply["card"] is None


class FakeWindow:
    def __init__(self, answer):
        self.answer = answer

    def create_file_dialog(self, *args, **kwargs):
        return self.answer


def test_choose_card_says_whether_a_card_was_chosen(bundle, card, monkeypatch):
    fake = types.ModuleType("webview")    # no window: pywebview isn't needed to test the bridge
    fake.FileDialog = types.SimpleNamespace(FOLDER=20)
    monkeypatch.setitem(sys.modules, "webview", fake)
    bridge = Bridge(bundle)
    bridge._attach(FakeWindow(None))
    assert bridge.choose_card()["chosen"] is False
    bridge._attach(FakeWindow([str(card)]))
    reply = bridge.choose_card()
    assert reply["chosen"] is True and reply["card"]["root"] == str(card)


def test_releases_are_listed_oldest_first_by_number():
    from picker.app import _by_version
    assert _by_version(["0.10", "0.2", "0.9", "1.0-beta"]) == ["0.2", "0.9", "0.10", "1.0-beta"]
