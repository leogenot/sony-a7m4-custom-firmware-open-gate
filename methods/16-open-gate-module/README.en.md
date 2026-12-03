# Method 16: open gate as a card module (milestone M2)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). It needs method 15's package: stock 6.02
with the start-up hook and `/usr/lib/pilot.so`. **Built and tested on a Mac only; not yet run on a camera.**

## What it does

`open_gate.so` brings beta's open gate to stock 6.02 from the card: 4K 3:2 (3840x2560) and 5.7K 3:2 (5760x3840), NTSC
and PAL, applied with the dial on stills, exactly as beta applies them. Movie-mode apply and the other kit modes are not
in this module.

- At start-up the loader calls the module once. It reads `mode.txt` from its card folder: `4k` or `5.7k` applies that
  mode; `off`, an empty or missing file, or anything else applies nothing and writes nothing.
- With a mode set, one background thread tries once a second for up to two minutes, waiting while the coprocessor isn't
  ready, the dial is on movie, or a site still holds foreign bytes (at start-up the stored record may not be filled in
  yet; foreign bytes write nothing). It stops at the first success, or at a non-stock `native_mode`.
- Before anything else it checks that appFw's dial getter (`native_mode`, `0x28ecdf8`) holds stock 6.02's five
  instructions; if not, it applies nothing.
- Every site's bytes are read before the first write. A site that holds neither its stock bytes nor an open-gate
  preset's bytes means nothing is written at all.
- Step 1 (`dmmwb4688_v1`, the taller raw write buffer) was a `DMMCFG.BIN` edit in beta. Here it is four CP RAM writes
  at the kit's own addresses (`0x1f786a0`..`0x1f7871c`), applied first in every preset.
- Everything is in RAM: a cold start brings stock back. Delete `mode.txt` (or write `off`) to stop applying it.

### Optional: the dead/hot-pixel fix (`ddx_fix`)

ArcaneLantern's open-gate dead/hot-pixel fix (`ddxbase_a7iv_v1`, the kit's Issue #18, commit `473a684`). In open
gate the sensor reads 4688 rows instead of stock 16:9's 3958, and the firmware reads its 16:9 defect-pixel list as if
it covered the full sensor: one half lands 366 rows off and the other half is lost, which leaves bright pixels across
the frame. The fix makes those modes use Sony's own full-sensor defect list instead.

- **Status: not yet run on an A7 IV.** The kit marks it offline-emulated only (its Unicorn emulation of 6.02's
  `cpapp-b.bin`); the same cause and mechanism were proven on a ZV-E1 (firmware 2.02). It is off unless you turn it on.
- **Turn it on:** create `pilot/modules/open_gate/ddx_fix` holding `on` (blanks around it are ignored). Anything else,
  or no file, leaves the fix out.
- **When it runs:** only after open gate itself applied (`result=ok`), in the same fuse window, and never with
  `mode.txt` off. It changes only the open-gate drive modes (NTSC 24p `0x08c0`/`0x28c0`, PAL 25p `0x0880`/`0x2880`
  with the taller open-gate readout); stock 16:9, Super 35 and stills take the firmware's own path unchanged.
- **Order:** every guard and site is read first. The four 16-byte guards around the sites must hold stock 6.02's
  bytes, each site its stock or its fixed bytes, and the commit word may already be fixed only if the whole cave is;
  otherwise nothing is written (`ddx_fix=refused`) and open gate stays applied. Then step 1, the 39 cave words at
  `0xb10f40`..`0xb10fdc` (unreachable on their own), then step 2, the one commit word at `0x7d9ea4` that branches
  there, each written by DMA and read back like open gate's own sites. If a write fails, the commit word goes back
  first, then the cave (the kit's put-back order); if the commit word itself can't go back, the cave is left in place
  so the branch never lands on zeros (cold start needed). If both are already in place, nothing is written.
- **Turn it off:** delete `ddx_fix` (or write anything but `on`), then cold start (battery out): the fix is in RAM only.
- **Log:** a `ddx_fix=` line just before `result=`: `applied`, `already_applied`, `refused` (with the address and
  why), `failed` (put back, or putting back failed too: cold start), or `off` when the file holds something else.

### If the camera crashes

- **During a write.** The loader's own fuse covers only module start-up, which finishes before open gate writes
  anything. So the module keeps its own fuse, `pilot/modules/open_gate/fuse`: `armed` while it writes camera memory,
  `clear` as soon as the write returns. If a write crashes the camera, the next start finds `armed`, applies nothing and
  logs `result=refused ... fuse armed`. Delete the `fuse` file to try again.
- **Later, because of the applied settings** (for example when recording starts). No fuse can see this, and the module
  applies the same mode at every cold start. To get back to stock: take the card out, or delete `mode.txt` (or write
  `off`), or create an empty `pilot/disable`. A cold start (battery out) then runs stock.

Each outcome goes to `pilot/modules/open_gate/module.log` on the card; the last line always starts with
`result=`:
`result=ok`, `result=off`, `result=refused` (a non-stock `native_mode`, or foreign bytes at a site / no single
family's stored record matching for the whole two minutes), `result=failed` (a write
failed and the touched sites were put back, or putting back failed: cold start), `result=gave_up` (still on movie or
the coprocessor still not ready after two minutes).

## Use it

1. Install method 15's package and copy its `card/pilot/` folder to the card's root (it holds `modules.json`,
   `hello.so`, `probe.so` and `open_gate.so`).
2. Create `pilot/modules/open_gate/mode.txt` on the card holding `4k` or `5.7k`.
3. Switch the camera on with the dial on stills, then read `pilot/modules/open_gate/module.log`.

## How it is built

- `native/card-loader/modules/open_gate/open_gate.c` is the module. It includes beta's `native/open-gate/og_mem.c`
  (coprocessor, `av-cam.bin` and `libmpr.so` access) and `og_reconcile.c` (check every site, undo, apply, roll back)
  unchanged. Only `pilot_module_init` is exported.
- `og_module.h` (the site image, the `native_mode` guard and the dead/hot-pixel fix's words and guards) and
  `og_config.h` (beta's camera constants) are generated by `a7m4/open_gate_module.py` from the kit's designs and
  committed (the fix's two designs are pinned by SHA-256 in that file):
  `python -I -c "import sys; sys.path.insert(0, '.'); from a7m4.open_gate_module import main; main()" --designs <kit>/windows/tools/modding/designs`.
- `native/card-loader/layout.json` pins the module's source, every file it includes and the built `open_gate.so`;
  method 15's `build` writes it to `card/pilot/` and `modules.json` after `hello.so` and `probe.so`.

## Tested on the Mac

- `tests/test_open_gate_module.py`: every file-backed site of the four presets holds its old bytes in stock 6.02's
  `CPAPP-B.BIN`, `av-cam.bin` and `libmpr.so`, and step 1's old values are in 6.02's `DMMCFG.BIN`. Regenerating the
  headers from the kit gives the committed bytes. The module's image is beta's with step 1 first. The guard's five
  instructions are stock 6.02 `appFw.so`'s at `0x28ecdf8`.
- The host simulation (`tests/native/open_gate_emu.c`) runs the module, `og_mem.c` and `og_reconcile.c` over stock
  6.02's files as fake camera memory:
  - mode off, missing, empty or unknown: no writes;
  - 4K and 5.7K, NTSC and PAL: exactly the preset's writes in order, step 1 first (296 and 405 DMA/`libmpr` writes);
  - a non-stock `native_mode`: zero writes and an immediate `result=refused` line;
  - a foreign byte at a site: retried for the window, zero writes, then `result=refused`; the same byte turning stock
    on the third try applies the preset then;
  - dial on movie: retries, logs the wait once, gives up after the window; back on stills it applies on the next try;
  - `ddx_fix` absent or not `on`: only open gate's writes. `on`: open gate's writes, then the 39 cave words, then
    the commit word, all inside the fuse. A changed guard or site byte: no fix writes, open gate still `result=ok`.
    A failing commit write: the commit word put back, then the cave, leaving no byte changed. A commit word that
    can't go back: the cave keeps its fixed words. Already applied: no
    writes. Mode off, or no open gate applied: no writes.
- The fix's 40 old values and four guards are stock 6.02 `CPAPP-B.BIN`'s (the SHA-256 both designs name), no open-gate
  site touches any of them, and a design that isn't the pinned one is refused.
- `tests/test_card_loader.py`: `open_gate.so` builds reproducibly with the pinned Zig, exports only
  `pilot_module_init`, needs only `libc`, `libdl` and `libpthread`, and uses no symbol newer than GLIBC_2.17.

## What the camera run must check

- The module's log reaches `result=ok` with `mode.txt` set to `4k`, then `5.7k`, on stills; stills and the movie
  pipeline then record 3840x2560 and 5760x3840 as beta does, and stock 16:9 with `mode.txt` removed.
- `native_mode` passes its guard on stock 6.02 (no `result=refused ... native_mode`).
- `libsencore`'s functions resolve from the module (no `gave_up ... coprocessor not ready` with the camera idle).
- Step 1 still takes effect when written at start-up rather than over USB after boot.
- The ~7 CP sites past the `CPAPP-B.BIN` image and the stored-record sites hold their stock bytes (no
  `result=refused ... foreign bytes` on a stock camera).
- Whether a short power-off (warm start) re-runs the loader and so the module; if not, the mode is lost until the next
  cold start (method 15's probe answers this).
- With `ddx_fix` on: `ddx_fix=applied`, then open-gate 24p/25p footage of a dark frame without the bright pixels it
  shows without the fix, and stock 16:9 footage unchanged. This is the fix's first A7 IV run.
