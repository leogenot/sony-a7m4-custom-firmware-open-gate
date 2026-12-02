# Method 17: a menu page for card modules (milestone M3, research)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15 and 16. **No module is
built yet.** Host chosen: the hidden De-Squeeze Display leaf (decision log, 2026-12-02); the map below is checked.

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
- Stock A7 IV hides the leaf: its column-19 flag (+0x52) and each row's (+0x6a) are 0. The kit's `dsqmenu_v7` sets
  them to 1 to show the item in MENU > Display Option (its custom-key and +0x18/+0x24 sites are for a custom key only).
- The leaf's title text id is at +0x0 (`0x021c6e17`) and its help at +0xc (`0x021c6e16`).
- **English text (step 1).** The kit's helper carries a code block (magic `DSQ7`) that makes its labels at run time,
  from the leaf's callbacks: `dlsym` finds the exported `ux::resmgr::ResourceManager::sys_getInstance`
  (stock 6.02 `libObj.so` `0x170a5c`, not appFw.so); its seven instructions are checked; the text maker is
  `sys_getInstance - 0x50a70` (`0x11ffec`, not exported), and its first eight instructions are checked; the instance
  pointer is read at `sys_getInstance + 0x1606fc`; each label is `maker(*(instance + 0x20), "label", out16)`, which
  returns a text id with top byte `0x01` (or -1), then written to the row's text (+0x8) and help (+0x10). It is a call
  (no hook). `out16` (likely a shared pointer that keeps the record alive) must stay valid, so it belongs in the
  module's static memory, and the call must run on the menu's own thread, as the kit's does.
- **Callback contract (step 2).** Same as beta's `og_menu.c`: getter `() -> u32` (the value shown), setter
  `(u32 raw)` (stock writes setting `0x815` at once, so ours must not call it), commit `(u32 alias)` with the row id
  (stock passes it to `0x1c18368`'s alias lookup). For this leaf, alias = 3273 + value.

## Open (what's left to build)

- **menu.so.** Not built yet. The design the map supports: at init, one checked batch (fuse armed) shows the leaf
  (+0x52 and the three rows' +0x6a) and swaps +0x78/+0x80/+0x88 to the module's getter, setter and commit; on the
  first getter call (the menu thread), make the five texts ("Open Gate", "Off", "4K 3:2", "5.7K 3:2", "Applies at the
  next start") and swap the title, help and row ids in a second checked batch. Setter stages; commit writes `4k`,
  `5.7k` or `off` to open gate's `mode.txt`.
- **Writing open gate's mode.txt from another module.** `PilotApi.file` is scoped to the calling module
  (`pilot_module_files.c` takes the module name from the table), so it can't write open gate's file. The loader finds
  `Fsys_Open`/`Write`/`Flush`/`Close` with `dlsym(RTLD_DEFAULT, ...)` (`pilot_fsys.c`), so menu.so can resolve them
  the same way and write `get_module_dir("open_gate")` + `mode.txt`, copying the loader's write-new-file sequence
  (`pilot_fsys_write_new_file`, including its reopen-and-flush step). No pilot.h change.
- **Lazy labels.** The list may show Sony's texts until the leaf's getter first runs (the kit does the same).

## Checks to prove (draft)

- On the camera: the page shows every module in `modules.json` with its switch; a switch change applies without a
  reboot or says that it needs one; the camera's own menus are unchanged with the card out.
