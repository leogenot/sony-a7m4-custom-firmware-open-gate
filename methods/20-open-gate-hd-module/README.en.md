# Method 20: 1080p 3:2 open gate at 24p and 60p as a card module (milestone M6, not started)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15–19, beside method 16's
4K and 5.7K open gate. **Nothing here is built yet.** It gets its own planning round (scope, then interfaces) before any
code.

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

## Questions for its planning round

- Per frame rate (24p, 25p, 30p, 50p, 60p): route A or B, from the read-only probe on the recovered camera.
- If 60p is route B: build it as research (a sensor-readout probe) or leave it out and ship 24p first.
- Whether HD modes join open gate's module (one `mode.txt` with `1080p24` / `1080p60`) or a separate module.
- The H.264 level and bit rate for 1920x1280.

## Checks to prove (draft)

- On the Mac: every HD site's old bytes match stock 6.02's files; the module builds within the camera's limits.
- On the camera: 1920x1280 clips at 24p and (if reachable) 60p play back and carry 3:2 MP4 headers; with the mode off,
  stock 16:9 HD.
