# Card loader (Pilot-style), milestone M1

A way to add features to the A7 IV by putting module files on the SD card while the camera keeps running stock Sony
6.02. The package flashes a start-up hook and a resident loader; each feature is one file in the card's `pilot/`
folder. This milestone ships the loader and two test modules. It proves the mechanism; real features come in later
milestones (`plans/card-erlla.md`, `ROADMAP.md`).

The loader ports [Himpq/Pilot](https://github.com/Himpq/Pilot)'s resident core (GPLv3; this project is
GPL-3.0-only). Provenance and every change are in [`native/card-loader/NOTICE.md`](../../native/card-loader/NOTICE.md).
The card rules and the module ABI (version 3) are in [`docs/card-layout.md`](../../docs/card-layout.md) and
[`native/card-loader/pilot.h`](../../native/card-loader/pilot.h).

## What the package flashes

This is not only a hook. The builder takes Sony's **official 6.02** `BODYDATA.DAT` and changes three things the camera
keeps after the card comes out:

- **A start-up hook and a resident loader in `/usr`** (`nflasha15`). `lib/appFw.so` gains a 38-byte island in the free
  space after its first code segment; `DT_INIT`'s closing `ldp x29, x30, [sp], #0x10` becomes a branch to it. The
  island `dlopen`s `/usr/lib/pilot.so` (`RTLD_NOW | RTLD_GLOBAL`), ignores the result, and runs the instruction it
  displaced. `/usr/lib/pilot.so`, the loader, is a new file. The only bytes of `appFw.so` that differ from stock are
  the branch word, the island and the first segment's two size fields.
- **v0.1.3's unlocked updater** (`0400_updater/dev/nflasha1`, same partition size), so the signed package installs.
  Stock 6.02's updater accepts only Sony-signed packages. v0.1.3's updater trusts the published key: its
  `boot/initrd.img` holds `keys/published/A7M4_updater_public.pem`, and its four updater libraries carry the
  `verifyKey` bypass stub. It stays on the camera, so later unofficial packages install without Sony's signature.
- **A new warm-boot marker**: `nflasha5` goes `WBI2` → `WBI3`, so a stock RAM snapshot can't skip the hook.

The package is signed with the published key the beta releases use. Going back to plain stock means installing
Sony's official 6.02 package again; removing the card doesn't undo these three changes.

## What "stock" means with the card out

With no card holding `pilot/`, the loader polls for about 60 seconds, finds nothing, and loads nothing. Take the card
out (or put a `pilot/disable` file on it) **and do a battery-out cold start**: a warm power-on may restore a RAM
snapshot taken while modules were running. After that cold start the camera runs Sony's code with the hook and an idle
loader, plus the unlocked updater and marker above.

## Build it (on a computer, never on the camera)

```
python -m a7m4.card_loader build \
    --official     firmware/BODYDATA-6.02.DAT \
    --updater-from firmware/BODYDATA-custom-v0.1.3.DAT \
    --zig          tools/zig-aarch64-macos-0.15.2/zig \
    --debugfs      "$(brew --prefix e2fsprogs)/sbin/debugfs" \
    --private-key  keys/published/A7M4_updater_private.pem \
    --public-key   keys/published/A7M4_updater_public.pem \
    --output       out/card-loader
```

Needs the pinned Zig 0.15.2 and e2fsprogs (`brew install e2fsprogs`). The output directory gets `BODYDATA.DAT`, a
`card/pilot/` folder to copy to the card, and `verification.json` (the build evidence; `camera_io` and `camera_tested`
are both `false`). `tools/verify_sd_package.py` audits the package during the build.

## The card

Copy the builder's `card/pilot/` to the root of a card. The full tree and who writes each file are in
[`docs/card-layout.md`](../../docs/card-layout.md); in short:

```
pilot/<id>.so                 a module, on. The loader loads every one, in id order.
pilot/off/<id>.so             a module, off. The loader never reads off/.
pilot/disable                 optional: the loader loads nothing from this card.
pilot/log.txt                 loader: the card it chose, then one line per module per boot.
pilot/loader.txt              loader: what ran on the last boot (ABI, features, version, drive).
pilot/state/<id>/fuse.log     loader: that module's crash guard.
pilot/state/<id>/retry        you or the picker: a token that lets a quarantined module try again.
pilot/modules/<id>/           the module's own folder: config.txt (options), module.log.
```

- **Adding and removing features.** Put a module file in `pilot/` to turn it on; delete it or move it to `pilot/off/`
  to turn it off. There is no list to edit.
- **Which card.** The loader claims only a card that has a `pilot/` folder. A card with only `DCIM` is never claimed
  or written, so a plain card in one slot can't hide the module card in the other. If both cards hold `pilot/` when
  it first finds one, it takes the lowest drive letter and logs both. (Which letter is slot 1 isn't known on the A7
  IV yet.)
- **One module at a time.** A module with a bad name or bad metadata, one built for another loader, one that fails to
  load, or one whose init fails is skipped on its own; the others still load.
- **Crash guard.** Before a module's code runs, the loader writes `ARMED` to that module's `fuse.log`, and `COMPLETE`
  after its init returns. If the camera dies in between, the next start writes `TRIPPED` and skips **only that
  module** from then on. To try it again, write 16 new hex digits to `pilot/state/<id>/retry`; a token is used once.
  A battery pull while a module is armed quarantines it too; a retry clears it.

## Modules

- **hello** logs one line, proving the loader listed it, read its metadata, staged it, resolved its init symbol,
  bound its API and called it.
- **probe** logs the drive letter the loader claimed, a boot counter kept in its own card folder, the monotonic and
  boot time when it ran, whether `/tmp_wbshd` still holds the marker it left at an earlier start, and whether
  `libmpr.so` is loaded yet when modules start (`libmpr=0` loaded, `-8` not yet).
  - The probe only runs when `DT_INIT` runs. A power-on that restores the warm-boot RAM snapshot skips `DT_INIT`, so
    nothing loads and nothing is logged. Switch the camera on N times and compare `boot_count`: a rise of N means every
    power-on ran `DT_INIT`.

## What is and isn't tested

Tested on a Mac (`tests/test_card_loader.py`, `tests/native/card_loader_emu.c`, `tests/test_firmware_repack.py`):

- the package builds from the official DAT, verifies with the published public key, and two builds are identical;
- the changed TAR members are exactly `nflasha15`, `nflasha1`, `nflasha5` and their two checksum manifests; `/usr`
  reopens with every stock file identical except `appFw.so`, plus `pilot.so`;
- the loader, compiled for the Mac against stand-ins for Sony's file calls: adding a module file loads it; deleting it
  or moving it to `off/` skips only that module; each kind of broken module is skipped on its own; a crash quarantines
  only that module and a retry token clears it once; a plain card never hides the module card; `disable` stops
  everything; `patch_set` checks every old byte first and rolls back on a failed write, on both `appFw.so` and
  `libmpr.so`.

### Hardening bench

One command runs the whole bench (the host parts need only a C compiler; the parts that need the pinned Zig, Unicorn
or the stock 6.02 firmware skip cleanly without them):

```sh
python -m pytest tests/test_card_loader.py tests/test_card_loader_hardening.py
```

`tests/test_card_loader_hardening.py` builds the loader with AddressSanitizer and UBSan and replays, on the Mac:

- a power cut before, in the middle of, and after every card write of a first and a later boot, and before every
  Fsys call: at most the module whose guard window was open is quarantined at the next boot, and a module only ever
  runs while its ARMED record is on the card;
- fuse.log cut at every byte, damaged or oversized guard files, a full card, a write-protected card, a card pulled
  before any Fsys call, and a card swapped for a plain one (which is never written);
- odd, long and non-ASCII file names, empty and truncated modules, the 8 MiB total, no card, a card that mounts late
  or never, two cards, and `disable` as a file or a folder;
- a retry token clears exactly one crash: not again after a power cut that tears fuse.log, and not when it was
  written while the module was still healthy;
- `tests/native/card_loader_units.c`: mutation fuzzing of the FILEINFO, `.pilot.meta`, fuse.log and retry readers,
  random patch sets, and every protect-failure pattern over a three-patch set;
- the island run under Unicorn inside stock `appFw.so`'s own `DT_INIT` (registers, stack and the caller's frame match
  stock with dlopen succeeding or failing), the built ELFs' imports against 6.02's own glibc, no executable stack or
  extra constructor, the constructor's timing and errno, the loader's stack use, the full `dc cvau`, `dsb ish`,
  `ic ivau`, `dsb ish`, `isb` sequence after a patch, and the built package diffed against stock byte by byte.

The build links every shared object with `-z defs`, so a module that needs a symbol nothing provides fails to build
instead of failing dlopen on the camera.

`python tests/card_loader_mutants.py` breaks the loader 22 ways and shows each hardening test fails on at least one.

**Not tested: the camera.** Nothing in this method touches hardware. Still to record on the first camera session: the
raw `Fsys_FindFirst`/`FindNext` statuses and FILEINFO layout (read from appFw.so's own code, not yet run), the
`Fsys_GetMountDrives` bit-to-letter mapping, which drive is slot 1, when `libmpr.so` loads, and whether `DT_INIT`
runs the island on every power-on.

## Installing

Install only once the **Multi-port Fastboot cable** recovery path works: the loader can't remove itself from the
read-only `/usr`, so a bad loader needs that cable. The camera has **not** been tested with this package.
