# Features

> [!IMPORTANT]
> **This project has stopped.** For these features, use [Erlla's firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) (see the [README](README.md)).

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
- **Saves:** what Erlla's method writes to the camera's own storage while you use it. When a feature is ported,
  everything in this column moves to the module's own folder on the card (`pilot/modules/<id>/`), never the camera's
  settings, so taking the card out still gives you stock.
- **Card status:**
  - *planned (main app only):* everything it needs is in the main app, so it can be a card module once the loader
    works (M1, M2).
  - *planned with the CP helper:* it changes the CP's code. Once the CP helper (M1b) is flashed, a card module can
    patch the CP's code in memory, so it can be a card module (M5).
  - *needs the encoder helper (M1c):* it changes the encoder's code, which only the planned encoder helper can patch
    from the card.
  - *flash-only unless rebuilt RAM-only:* it depends on data written to the camera's flash, and would have to be
    redesigned to work from memory.
  - *not classified yet:* it doesn't fit the statuses above. Its note says what is unknown.

The CP and encoder helpers are small, generic pieces flashed once, like the loader. They do nothing until a card
module asks them to patch something ([ROADMAP.md](ROADMAP.md)). Because they use the same free space in the CP and
encoder images as Erlla's flashed features, our card build and Erlla's flashed build can't be installed on the same
camera.

## Features

| # | Feature | Patches | Saves | Card status |
|---|---|---|---|---|
| [03](methods/03-fl2-fl3/README.en.md) | FL2 / FL3 Creative Looks (from the FX2) | Main app, CP, FX2 colour data, CP NOR | Colour data on the CP NOR and the settings copies | flash-only unless rebuilt RAM-only: it writes the colour data to the CP's separate NOR flash chip, which stays on the camera |
| [04](methods/04-third-party-battery/README.en.md) | Third-party batteries: show the percentage, drop the caution | Main app (`appFw.so` only) | Nothing | planned (main app only) |
| [05](methods/05-third-party-lens-af/README.en.md) | Third-party lens AF capability filter (untested upstream) | CP | Nothing | planned with the CP helper |
| [06](methods/06-custom-sounds/README.en.md) | Custom shutter and focus sounds | Main app, resources, CP | Imported sounds and their settings | planned with the CP helper |
| [07](methods/07-custom-aspect-ratios/README.en.md) | Custom aspect ratios (17:6, 65:24, 5:4, 7:6, 21:9, 2.35:1) | Main app, resources, CP | The chosen ratio (`/setting/custom_aspect_v2.dat`) | planned with the CP helper |
| [08](methods/08-custom-lut/README.en.md) | Custom LUTs imported from the card | Main app, resources, CP | Imported looks and their settings | planned with the CP helper |
| [10](methods/10-awb-priority/README.en.md) | White balance tuning (AWB priority values) | CP | Nothing | planned with the CP helper |
| [11](methods/11-open-gate/README.en.md) | Open gate: 3:2 full-sensor video | Erlla: main app, CP, av-cam, DmmCfg. The flashed betas: `appFw.so`, DmmCfg and strings only | Per-slot modes (`/setting/og_mr_slots.dat`) | open gate 4K/5.7K 24/25p: planned (M3). 3.5K 60p and the other 60p modes: needs the encoder helper (M1c) |
| [12](methods/12-uncropped-4k60-ff/README.en.md) | Uncropped full-frame 4K 60p / 50p | Main app, `libInfraAvbbc.so`, CP, av-cam | Per-slot modes | needs the encoder helper (M1c) |
| [13](methods/13-suppress-ntsc-pal-popup/README.en.md) | Suppress the NTSC/PAL start-up popup and the XAVC HS 4:2:2 10-bit playback popup | Main app (`appFw.so` only) | Nothing | planned (main app only) |
| [14](methods/14-bypass-media-speed-check/README.en.md) | Skip the card speed-class check for movies | Main app (`libmpr.so`, optionally `appFw.so`) | Nothing | planned (main app only) |
| [15](methods/15-oversampled-35k-1080p/README.en.md) | 3.5K oversampled full-frame 1080p | Main app, CP, av-cam (same pipeline as 11 and 12) | Per-slot modes | planned: CP helper + encoder tables; one part needs the encoder helper |
| [16](methods/16-native-3d-lut/README.en.md) | Sony's native 3D LUTs with your own `.cube` files | Main app, CP (new CP code), DmmCfg | Imported LUTs (`/log/lut`) | planned with the CP helper |
| [17](methods/17-oversampled-58k-pal50p/README.en.md) | 5.8K oversampled PAL 50p video | Main app, CP (new CP code); encoder and `libmpr.so` stay stock | Per-slot modes | planned with the CP helper |
| [18](methods/18-display-color-calibration/README.en.md) | Rear LCD colour calibration | Main app (`appFw.so`, `libObj.so`), CP | The calibration (`/setting/dcal.bin`) | planned with the CP helper |
| [19](methods/19-usb-ssd-recording/README.en.md) | Record photos and video to an external USB-C SSD | Main app (`appFw.so`), resources, two more system libraries (`libInfraMediaCommon.so`, `libInfraMediaDetect.so`), and a new background program started at boot. No CP or encoder changes | On/off and target slot (`/setting/usb_ssd.bin`) | not classified yet: needs research (note on 19) |
| [20](methods/20-exposure-waveform-v2/README.en.md) | Live exposure waveform, and the level gauge on the histogram screen | Main app (`appFw.so`), resources, CP (new CP code) | Its two on/off choices, in the camera's own settings | planned with the CP helper |

Notes:

- **13** is the first module after the loader: the XAVC HS 4:2:2 10-bit playback popup, as a small module in the style
  of Pilot's own ([ROADMAP.md](ROADMAP.md)).
- **11:** a card version of 4K and 5.7K 3:2 at 24p/25p has been written and tested on a computer only: `appFw.so` patched
  in memory, and four writes to the CP's memory instead of the `DmmCfg.bin` edit. It is kept on the
  [`card-loader-open-gate`](https://github.com/leogenot/sony-a7m4-custom-firmware-open-gate/tree/card-loader-open-gate)
  branch. Erlla's current method also changes the CP and the encoder, for the 3.5K 60p mode and the hot-pixel fix.
- **12** and **15:** most of 15's encoder changes are table data a card module can write to memory, as the open gate
  module already does; one part (choosing the right encoder table row) needs encoder code. 12 changes the encoder's
  code outright (a locking fix and the full-frame proxy routing), so it waits for the encoder helper. 12 also patches
  `libInfraAvbbc.so`, which card modules can't reach yet (see 18).
- **16** and **17** are ported by Erlla from
  [xcsilent/a7iv-video-extensions](https://github.com/xcsilent/a7iv-video-extensions) (Apache-2.0).
- **18** also patches `libObj.so`, for its on-screen calibration panel. Card modules can only patch `appFw.so` and
  `libmpr.so` so far, so that library has to be added to the module contract first.
- **19** has no CP or encoder part, but "main app only" doesn't fit either. Three things are unknown:
  - whether a card module can start and stop the background program that switches the USB-C port to host mode. Erlla
    starts it from a flashed start-up script.
  - whether the two media libraries can be patched in memory, and early enough. One of Erlla's hooks runs when card
    detection starts, which is before a module can be read from the card.
  - how it works alongside the module card. The SSD takes the place of one card slot, so the module card would have to
    be in the other one.
- **20** is ported by Erlla from
  [Hearts-Ace/sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware). The waveform needs
  the CP. The level gauge switch changes only the main app and its
  menu strings, so it could come earlier as its own module.

## Tools, not features

These methods are tools for installing, recovering and inspecting the camera. They don't add camera features, so
they won't be card modules.

| # | Method | What it is for |
|---|---|---|
| [00](methods/00-sd-recovery/README.en.md) | SD update recovery | From Fastboot, reboot into the camera's SD updater to reinstall a `BODYDATA.DAT` |
| [01](methods/01-custom-signing/README.en.md) | Custom update signing | Let the updater accept packages signed with your own key |
| [02](methods/02-firmware-version/README.en.md) | Reported firmware version | Change the version number the camera reports |
| [09](methods/09-shell-access/README.en.md) | Shell and SSH access | Root terminal over the network, USB or the Multi port |
