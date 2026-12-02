# Method 15 — Card loader (Pilot-style), milestone M1

A way to add features to the A7 IV by putting files and flags on the SD card while the camera keeps running stock Sony
firmware. The firmware carries only a tiny start-up hook and a resident loader; the feature modules live on the card.
This milestone (M1) ships the loader and two test modules only — it proves the mechanism. Real features come in later
milestones (see `plans/card-loader.md` and `ROADMAP.md`).

The loader is a port of [Himpq/Pilot](https://github.com/Himpq/Pilot)'s resident core (GPLv3; this project is
GPL-3.0-only). Provenance and the exact changes are in [`native/card-loader/NOTICE.md`](../../native/card-loader/NOTICE.md).

## What the package is

The builder takes Sony's **official 6.02** `BODYDATA.DAT` and changes only what the loader needs:

- `lib/appFw.so` (in `nflasha15`, the `/usr` image) gains a ~40-byte start-up island in the free space after its first
  code segment. `DT_INIT`'s closing `ldp x29, x30, [sp], #0x10` becomes a jump to the island, which `dlopen`s
  `/usr/lib/pilot.so` (`RTLD_NOW | RTLD_GLOBAL`), ignores the result, and then runs the instruction it displaced. The
  only bytes that differ from stock `appFw.so` are that branch word, the island, and the first segment's two size
  fields.
- `/usr/lib/pilot.so` is added — the resident loader. Its worker thread polls for the card, reads `/pilot`, and loads
  the modules.
- `0400_updater/dev/nflasha1` is replaced with **v0.1.3's unlocked updater** (same partition size), so the signed
  package installs. Stock 6.02's updater accepts only Sony-signed packages. v0.1.3's updater trusts the published key:
  its `boot/initrd.img` holds `keys/published/A7M4_updater_public.pem`, and all four updater libraries carry the
  `verifyKey` bypass stub.
- `nflasha5`'s warm-boot marker goes `WBI2` → `WBI3`, so a stock RAM snapshot can't skip the hook.

The package is signed with the published key the beta releases use.

## Build it (on a computer, never on the camera)

```
python -m a7m4.card_loader build \
    --official   firmware/BODYDATA-6.02.DAT \
    --updater-from firmware/BODYDATA-custom-v0.1.3.DAT \
    --zig        tools/zig-aarch64-macos-0.15.2/zig \
    --debugfs    "$(brew --prefix e2fsprogs)/sbin/debugfs" \
    --private-key keys/published/A7M4_updater_private.pem \
    --public-key  keys/published/A7M4_updater_public.pem \
    --output     out/card-loader
```

Needs the pinned Zig and e2fsprogs (`brew install e2fsprogs`). The output directory gets `BODYDATA.DAT`, the
`card/pilot/` tree to copy to the SD card, and `verification.json` (the build evidence; `camera_io` and `camera_tested`
are both `false`).

## Card layout

Copy the builder's `card/pilot/` to the root of the SD card:

```
/pilot/modules.json     the modules to load, in order: {"modules": ["hello.so", "probe.so"]}
/pilot/hello.so         test module: logs one line
/pilot/probe.so         start-up / warm-boot probe (see below)
/pilot/disable          optional: if present, the loader loads nothing
```

The loader writes back to the card as it runs:

```
/pilot/log.txt                  the main log (startup line, per-module load lines)
/pilot/fuse.log                 the crash fuse (ARMED → COMPLETE, or TRIPPED)
/pilot/modules/<name>/          each module's own data directory
/pilot/modules/<name>/module.log  that module's log
```

`/tmp_wbshd/pilot` on the camera's scratch filesystem holds staged copies of the modules and a pre-mount runtime log —
not the fuse or the module logs.

### `disable`

Create an empty `/pilot/disable` on the card and the loader loads nothing — the camera behaves as stock. Use it to
recover from a bad module without pulling the card.

### The fuse

Before loading a module set, the loader writes `ARMED` with a hash of that set to `/pilot/fuse.log`, and `COMPLETE`
when they all finish. If a module crashes the camera during load, the next start sees `ARMED` with no `COMPLETE`,
writes `TRIPPED`, and skips that exact set — so one bad module can't wedge the camera in a boot loop.

## Modules

- **hello** logs a single line, proving the loader staged it, resolved its init symbol, bound its API, and called it.
- **probe** logs the drive letter that mounted, a boot counter kept in its own card directory, the monotonic/boot time
  and uptime when it ran, and whether `/tmp_wbshd` still holds the marker it left at an earlier start
  (`tmp_marker=present|absent`).
  - The probe only runs when `DT_INIT` runs. A power-on that restores the warm-boot RAM snapshot skips `DT_INIT`, so
    nothing loads and nothing is logged.
  - To find out whether power-ons restore the snapshot, switch the camera on N times and compare `boot_count`: a rise
    of N means every power-on ran `DT_INIT`; a smaller rise means the others were restores.

## What is and isn't tested

Tested on a Mac, with evidence (`tests/test_card_loader.py`, `tests/native/card_loader_emu.c`):

- the package builds from the official DAT and verifies with the published public key;
- the changed TAR members are exactly `nflasha15`, `nflasha1`, `nflasha5` and their two checksum manifests;
- the rebuilt `/usr` reopens, every stock file byte-identical except `appFw.so`, with `pilot.so` added;
- `appFw.so` differs from stock only at the branch word, the island and the segment sizes;
- two builds are byte-identical;
- the loader, compiled for the host against Fsys shims, obeys its card rules: `disable` blocks everything, a crash in
  init arms then trips the fuse, no card for the whole poll window loads nothing, and modules load in `modules.json`
  order.

**Not tested here: the camera.** Nothing in this method touches hardware. Whether `DT_INIT` runs the island on every
power-on, whether the test module's line appears, and the cold/warm start times are the camera run (Check 5 in the
plan), still to do.

## Installing

Install only once the **Multi-port Fastboot cable** recovery path works (see `out/recovery/` and the recovery method):
a bad loader needs that cable to recover, since the loader can't remove itself from the read-only `/usr`. The camera
has **not** been tested with this package yet.
