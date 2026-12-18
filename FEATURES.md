# Features

Each of [Erlla's methods](README.en.md#2-modification-methods), and whether it can become a card module on stock
firmware 6.02. Nothing here has been tested as a card module on a camera yet. The [roadmap](ROADMAP.md) gives the
order.

## What the columns mean

- **Patches:** the parts of the camera Erlla's method changes, from its README.
  - *Main app:* `appFw.so` (menus and camera logic) and `libmpr.so` (recording and media checks), both in the main
    system image. A card module can patch these in memory after start-up, as the open gate module does (note on 11).
  - *CP:* `CPAPP-B.BIN`, the program of the image processor. Erlla changes it in flash, which also means syncing the
    CP's separate NOR chip.
  - *av-cam:* `av-cam.bin`, the video encoder's program.
  - *Resources:* menu strings and icons. *DmmCfg:* `DmmCfg.bin`, the memory-buffer table.
- **Saves:** what Erlla's method writes to the camera's own storage while you use it. A card module would keep this
  on the card instead.
- **Card status:**
  - *planned (main app only):* everything it needs is in the main app, so it can be a card module now.
  - *needs image-processor research:* it changes the CP or the encoder. Running that from the card needs research
    first ([ROADMAP.md](ROADMAP.md), M4).
  - *flash-only unless rebuilt RAM-only:* it depends on data written to the camera's flash, and would have to be
    redesigned to work from memory.

## Features

| # | Feature | Patches | Saves | Card status |
|---|---|---|---|---|
| [03](methods/03-fl2-fl3/README.en.md) | FL2 / FL3 Creative Looks (from the FX2) | Main app, CP, FX2 colour data, CP NOR | Colour data on the CP NOR and the settings copies | flash-only unless rebuilt RAM-only |
| [04](methods/04-third-party-battery/README.en.md) | Third-party batteries: show the percentage, drop the caution | Main app (`appFw.so` only) | Nothing | planned (main app only) |
| [05](methods/05-third-party-lens-af/README.en.md) | Third-party lens AF capability filter (untested upstream) | CP | Nothing | needs image-processor research |
| [06](methods/06-custom-sounds/README.en.md) | Custom shutter and focus sounds | Main app, resources, CP | Imported sounds and their settings | needs image-processor research |
| [07](methods/07-custom-aspect-ratios/README.en.md) | Custom aspect ratios (17:6, 65:24, 5:4, 7:6, 21:9, 2.35:1) | Main app, resources, CP | The chosen ratio (`/setting/custom_aspect_v2.dat`) | needs image-processor research |
| [08](methods/08-custom-lut/README.en.md) | Custom LUTs imported from the card | Main app, resources, CP | Imported looks and their settings | needs image-processor research |
| [10](methods/10-awb-priority/README.en.md) | White balance tuning (AWB priority values) | CP | Nothing | needs image-processor research |
| [11](methods/11-open-gate/README.en.md) | Open gate: 3:2 full-sensor video | Erlla: main app, CP, av-cam, DmmCfg. The flashed betas: `appFw.so`, DmmCfg and strings only | Per-slot modes (`/setting/og_mr_slots.dat`) | open gate 4K/5.7K 24/25p: planned. 3.5K 60p (and the other 60p modes): needs image-processor research |
| [12](methods/12-uncropped-4k60-ff/README.en.md) | Uncropped full-frame 4K 60p / 50p | Main app, CP, av-cam | Per-slot modes | needs image-processor research |
| [13](methods/13-suppress-ntsc-pal-popup/README.en.md) | Suppress the NTSC/PAL start-up popup and the XAVC HS 4:2:2 10-bit playback popup | Main app (`appFw.so` only) | Nothing | planned (main app only) |
| [14](methods/14-bypass-media-speed-check/README.en.md) | Skip the card speed-class check for movies | Main app (`libmpr.so`, optionally `appFw.so`) | Nothing | planned (main app only) |
| [15](methods/15-oversampled-35k-1080p/README.en.md) | 3.5K oversampled full-frame 1080p | Main app, CP, av-cam (same pipeline as 11 and 12) | Per-slot modes | needs image-processor research |
| [16](methods/16-native-3d-lut/README.en.md) | Sony's native 3D LUTs with your own `.cube` files | Main app, CP (new CP code), DmmCfg | Imported LUTs (`/log/lut`) | needs image-processor research |
| [17](methods/17-oversampled-58k-pal50p/README.en.md) | 5.8K oversampled PAL 50p video | Main app, CP (new CP code); encoder and `libmpr.so` stay stock | Per-slot modes | needs image-processor research |
| [18](methods/18-display-color-calibration/README.en.md) | Rear LCD colour calibration | Main app (`appFw.so`, `libObj.so`), CP | The calibration (`/setting/dcal.bin`) | needs image-processor research |

Notes:

- **13** is the first module after the loader: the XAVC HS 4:2:2 10-bit playback popup, as a small module in the style
  of Pilot's own ([ROADMAP.md](ROADMAP.md)).
- **11:** a card version of 4K and 5.7K 3:2 at 24p/25p has been written and tested on a computer only: `appFw.so` patched
  in memory, and four writes to the CP's memory instead of the `DmmCfg.bin` edit. It is kept on the
  [`card-loader-open-gate`](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/tree/card-loader-open-gate)
  branch. Erlla's current method also changes the CP and the encoder, for the 3.5K 60p mode and the hot-pixel fix.
- **16** and **17** are ported by Erlla from
  [xcsilent/a7iv-video-extensions](https://github.com/xcsilent/a7iv-video-extensions) (Apache-2.0).

## Tools, not features

These methods are tools for installing, recovering and inspecting the camera. They don't add camera features, so
they won't be card modules.

| # | Method | What it is for |
|---|---|---|
| [00](methods/00-sd-recovery/README.en.md) | SD update recovery | From Fastboot, reboot into the camera's SD updater to reinstall a `BODYDATA.DAT` |
| [01](methods/01-custom-signing/README.en.md) | Custom update signing | Let the updater accept packages signed with your own key |
| [02](methods/02-firmware-version/README.en.md) | Reported firmware version | Change the version number the camera reports |
| [09](methods/09-shell-access/README.en.md) | Shell and SSH access | Root terminal over the network, USB or the Multi port |
