# Method 17: a menu page for card modules (milestone M3, not started)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15 and 16. **Nothing here is
built yet.** It gets its own planning round (scope, then interfaces) before any code.

## Goal

One page in the camera's own menu that lists the loaded modules and their switches, so features are turned on and off
on the camera instead of by editing files on the card.

## What exists today

- Pilot's `menu_ui` module does this on the A6700 2.00. It reaches the camera's popup (`0x2A7`) and busy (`0x260`)
  screens and the menu tables through about 50 fixed A6700 addresses.
- On our beta line, open gate's menu takes over Erlla's Custom Shutter Sound page (mids 1592–1597, options 5607–5630),
  which only exists in v0.1.3. Stock 6.02 has no spare registered page.
- An earlier attempt to add our own item to Media showed no title and couldn't be selected
  (`methods/11-open-gate/README.en.md`, "Limits").

## Questions for its planning round

- Where the page lives on stock 6.02 (which existing Sony page or menu group can host it) and how many rows it needs.
- Whether module switches are saved on the card or in the camera's own settings.
- What M2's open gate exposes on the page (mode, frame-rate limits).

## Checks to prove (draft)

- On the camera: the page shows every module in `modules.json` with its switch; a switch change applies without a
  reboot or says that it needs one; the camera's own menus are unchanged with the card out.
