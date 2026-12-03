# Method 20: 1080p 3:2 open gate at 24p and 60p as a card module (milestone M6, probe built)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15–19, beside method 16's
4K and 5.7K open gate. **Built so far: `hd_probe.so`, read only.** `open_gate_hd.so` (24p/25p by route A, 60p refused)
is not built: its HD output-size site lives only in the coprocessor's runtime RAM, so the probe's dump has to locate it
first (see "Not built yet").

## Goal

XAVC S HD recorded at 3:2, 1920x1280, at 24p and at 60p (25p and 50p on PAL), from a card module on stock 6.02, chosen
like the other open gate modes (`mode.txt`, then the menu row from method 17).

## What exists today

The offline research of 24 November (`sony-a7iv-workspace/plans/open-gate-hd-research.md`) found:

- 4K open gate is five steps (raw buffer, sensor readout, output size, encoder descriptors and MP4 rows, rear screen).
  HD needs the same steps for its own tables: av-cam.bin holds 221 HD descriptors next to the 4K ones, and libmpr.so's
  `g_videoParamComb` has HD rows beside the 4K rows the kit edits.
- 1920x1280 is 9,600 macroblocks, over H.264 Levels 4.0–4.2, so the HD profiles need Level 5.0 or higher.
- **The deciding unknown is which sensor readout HD uses**, and it can differ per frame rate:
  - **Route A:** HD 24/25/30p runs on the 4K drive modes (`0x8c0` / `0x880`) and is scaled to 1080. Open gate's
    step 2 already opens those to full height, so only the output-size and encoder steps are new. Moderate work.
  - **Route B:** HD runs on the 3x-binned modes (`0xae0` / `0xb20` / `0xbc0`, 2334x1314). No full-height binned
    readout exists to borrow; the only 3:2 binned readout (`0x5002`, 2x, 3504x2336) would cap the frame rate. New sensor
    work, high risk. **60p most likely needs this route**, so 60p 3:2 may not be reachable.
- `alpha-hd-probe-0.1` was built to answer that on the camera (read-only); it has not run.

## The probe: `hd_probe.so` (read only)

Loaded after the Cine EI modules (`pilot/modules.json`). It reads coprocessor RAM the way method 16's open gate does,
read side only (beta's `native/open-gate/og_mem.c`): libsencore's `dmm_alloc` gives a 4 KB buffer, the probe maps it
from `/dev/mem` with `O_SYNC`, and `sen_dma_transfer` copies whole 64-byte lines from the coprocessor into it. It never
uses Pilot's `cp_mem`: the card loader ships that as stubs that answer every call with `PILOT_STATUS_UNSUPPORTED`
(`native/card-loader/pilot_cp_mem.c`), so a probe built on it could not read anything on the camera.

At start-up it opens that reader and checks that the coprocessor code it relies on holds stock 6.02's bytes (64 bytes at
`0x128000`, and the `movw`/`movt` pairs at CP `0x41df3c` and `0x4307b6` that build the movie size table's base
`0x143c734` and end `0x143c8a8`). libsencore and the coprocessor may not be ready when modules load, so, like open gate,
it retries every second for up to two minutes, logging `waiting: <why>` each time the reason changes. If libsencore's
functions are still not loaded, the buffer is not where beta expects it, or a guard still holds another byte, it logs
`result=refused` and reads nothing else. Then, every second for 15 minutes, it reads the state the kit's read-only
levels 8 and 15 report:

| CP address | What |
| --- | --- |
| `0x011d1194` | readout W x H, crop start, crop W x H, front end W x H |
| `0x011d11ac` | size source W x H and the **drive-mode id** |
| `0x0145091c` | second scaler: input, window start and size |
| `0x0143c734..0x0143c8a8` | the movie size table (`0x143c7bc` is the 4K class the kit's `outsz2560_v1` edits) |

Each time any byte changes it logs three lines to `pilot/modules/hd_probe/log` (`state <n>: drive_mode=... readout=WxH
...`, the scaler, size class 3's output) and writes the raw 420 bytes to `pilot/modules/hd_probe/state<n>.bin`. It never
writes camera memory: every DMA it makes goes from the coprocessor to its own buffer (the only direction in its source),
and it makes no `memory_patch` and no `cp_mem` call. The only bytes it writes are poison (`0xee`) into its own DMA buffer
before each read, as `og_mem.c` does, so a DMA that copied nothing can't pass for data.

### Camera procedure (probe first, per frame rate)

1. Open gate off: `pilot/modules/open_gate/mode.txt` absent or `off`.
2. Copy the card from this build; power on; wait for the shooting screen.
3. Within 15 minutes: set File Format XAVC S HD, then for each Rec Frame Rate in turn (24p, 30p, 60p, 120p on NTSC;
   25p, 50p, 100p on PAL) turn the dial to movie, wait 5 seconds on the live view, and note the time and frame rate.
   Then set XAVC S 4K 24p once, the known reference: drive mode `0x8c0` (NTSC) or `0x880` (PAL), readout 7032x3958,
   the size open gate's step 2 opens to 7032x4688.
4. Power off; send `pilot/modules/hd_probe/` (log and every `state<n>.bin`).

Reading it: a frame rate whose state shows drive mode `0x8c0` (NTSC) or `0x880` (PAL) is route A; `0xae0`, `0xb20` or
`0xbc0` (readout 2334x1314) is route B. The `state<n>.bin` size table, compared between the HD and 4K states, is what
locates HD's size class for `open_gate_hd.so`'s output-size step.

### Mac evidence

- `tests/test_hd_probe_module.py`: the committed header regenerates from stock 6.02's `cpapp-b.bin`; the guards are
  stock bytes; every guard and read fits og_mem.c's CP window and its 4 KB DMA buffer; the reads are runtime RAM beyond
  the loaded image; `0x143c7bc` is `outsz2560_v1`'s site; the source has no `cp_mem`, `memory_patch` or write call, and
  passes only the from-CP direction to `sen_dma_transfer`. The host emulator models the real loader (`cp_mem` answers
  `UNSUPPORTED`) and serves CP RAM through a fake libsencore DMA, as `tests/native/open_gate_emu.c` does for open gate.
  There the probe reads by DMA in whole lines and never calls `cp_mem`, logs each state change, waits for
  libsencore loaded after start-up, refuses after the retry window on a non-stock guard byte or without libsencore, and
  stops on a failed read. Every run checks for no DMA to the
  coprocessor, no `cp_mem` write or patch, no `memory_patch` and no changed coprocessor byte, and that the buffer is freed.
- `tests/test_card_loader.py`: `hd_probe.so` builds reproducibly with the pinned Zig, exports only
  `pilot_module_init`, needs only libc/libdl/libpthread, and is pinned in `native/card-loader/layout.json` after
  `cine_ei.so`.

## Not built yet: `open_gate_hd.so`

Planned: its own `pilot/modules/open_gate_hd/mode.txt` (`24p` or `60p`), refusing while open gate's own `mode.txt` is on;
24p/25p by route A (open gate's steps 1 and 2, then HD output size 1920x1080 -> 1920x1280, the A7 IV's XAVC S HD
descriptors and profiles at 1280 with Level >= 5.0, libmpr's HD comb rows 1, 3, 6, 8, 10 and MP4 sizes, rear screen as
4K); 60p refused with "60p needs the probe's readout result". What blocks it on the Mac:

- **Output size (step 3):** the size table is coprocessor runtime RAM (beyond `cpapp-b.bin`'s image, which ends at CP
  `0x1084110`), so no stock file holds the HD class's old bytes; the kit pinned 4K's (`000f7008` at `0x143c7bc`) from a
  camera read. The probe's `state<n>.bin` gives the same for HD.
- **Encoder (step 4):** av-cam.bin's 221 HD descriptors are multi-model; the A7 IV's subset is not identified yet.

## Questions for its planning round

- Per frame rate (24p, 25p, 30p, 50p, 60p): route A or B, from the read-only probe on the recovered camera.
- If 60p is route B: build it as research (a sensor-readout probe) or leave it out and ship 24p first.
- Whether HD modes join open gate's module (one `mode.txt` with `1080p24` / `1080p60`) or a separate module.
- The H.264 level and bit rate for 1920x1280.

## Checks to prove (draft)

- On the Mac: every HD site's old bytes match stock 6.02's files; the module builds within the camera's limits.
- On the camera: 1920x1280 clips at 24p and (if reachable) 60p play back and carry 3:2 MP4 headers; with the mode off,
  stock 16:9 HD.
