# Method 17: a menu page for card modules (milestone M3, research)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15 and 16. **No module is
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

## Map (stock 6.02, checked on the Mac)

`tests/test_module_menu_map.py` checks each line below against stock 6.02's `appFw.so`.

- ArcaneLantern's `dsqmenu_v7` (40 data patches, no instruction) holds its old bytes at every site in stock 6.02. The
  kit applies it to the running camera's memory; it works there (the kit's F1225). Its three leaf sites are in RELRO,
  where the file offset is the VA minus `0x10000`; the other 37 are in the first PT_LOAD (VA = file offset).
- Sony's De-Squeeze Display (leaf `0x5913fb8`, data index 1085, MENU > Display Option) has three rows at `0x3fea070`
  (stride `0x80`): ids 3273..3275, values 0, 1, 2 of setting `0x815`, text ids `0x021c6e1a`/`1c`/`1b`. Off, 4K 3:2 and
  5.7K 3:2 fit these values (`og_mode`).
- The leaf's rows (+0x58), getter (+0x78), setter (+0x80) and commit (+0x88) are `R_AARCH64_RELATIVE` pointers, the
  same fields beta's `og_menu.c` fills. A module can swap them in memory with `memory_patch`: the old value is the load
  base plus the addend, so the swap is checked like open gate's sites, and no instruction changes.
- The leaf is in RELRO (read-only after start-up). `memory_patch` makes the page writable for the write, then sets the
  segment's own flags back (`RW`), so the page stays writable afterwards.

## Open (needs a decision before code)

- **Which stock item to give up.** The only proven host is De-Squeeze Display. With the card in, it would set open
  gate instead and lose its own function (and clash with the kit's `dsqmenu_v7`, which uses the same leaf).
- **The row labels.** The rows keep Sony's texts ("Off", "1.3x", "2.0x") unless the module makes new text. The kit
  makes text like "2.25:1" as runtime text records (ids `0x01xxxxxx`) from code in its own helper. That code isn't in
  our clones (only the built `libJit_level37_dsqmenu_v7.so`), so the call it makes is not mapped yet.
- **Title and help.** The leaf's title and help stay Sony's ("De-Squeeze Display") for the same reason, so "takes
  effect at the next start" can't be shown yet.

## Checks to prove (draft)

- On the camera: the page shows every module in `modules.json` with its switch; a switch change applies without a
  reboot or says that it needs one; the camera's own menus are unchanged with the card out.
