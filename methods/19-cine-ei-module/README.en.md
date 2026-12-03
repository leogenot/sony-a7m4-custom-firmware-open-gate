# Method 19: Cine EI and Cine EI Quick as a card module (milestone M5: route A parked, route B built)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15–18. Research-grade:
whether the A7 IV can run Sony's Cine EI at all is unproven on a camera. Route A (data patches) is parked by proof;
route B (runtime state) ships a read-only probe and a `cine_ei.so` that, once the probe's log is back and confirmed,
lowers Log Shooting's values 1–3 inhibit counters through Sony's own `set_inh_status` (see "Route B" below).

## Goal

Sony's Cine EI and Cine EI Quick on the A7 IV: the sensor held at a base ISO, the exposure index applied to the
monitor and recorded in metadata only, with LUT monitoring, as on the FX3 and FX30.

## What exists today

- The A7 IV 6.02 firmware contains the Log Shooting code and its setting `0x02cf1443` (`00` Off, `01` Flexible ISO,
  `02` Cine EI Quick, `03` Cine EI). Setting `01` survived a cold boot and showed nothing: the Log Shooting rule
  names 14 product classes and omits the A7 IV's class, `LS` (`sony-a7iv-feature-research/docs/LUT.md`).
- Project Wildcard (Mehanna98) unlocks Cine EI on the a6700 2.00 in RAM by lifting several gates, including the
  Log Shooting menu permissions and the valid Cine EI pairs (`src/a6700_cine_ei_ram.c`). The a6700 already has
  Flexible ISO natively; the A7 IV doesn't, so more gates are expected here.

## Map (stock 6.02, checked on the Mac; in progress)

`tests/test_cine_ei_map.py` checks each fact marked *pinned* against stock 6.02's `appFw.so` (sha256 `1e1b9202…`).
Wildcard's sites were read from its a6700 2.00 sources (`src/a6700_cine_ei_patch_spec.h`, `src/a6700_cine_ei_ram.c`);
none of its addresses is reused here.

**A7 IV parameter ids** (*pinned*, from the generated `PRM_*` name-pointer array at `0x575dfe0`):

| a6700 2.00 | A7 IV 6.02 | Name |
| --- | --- | --- |
| `0x467` | `0x3a3` | `PRM_setting_log_shooting` |
| `0x506` | `0x3a9` | `PRM_setting_base_sensitivity` (Base ISO) |
| `0x507` | `0xb45` | `PRM_setting_base_iso_switch_ei` |
| `0x508`..`0x50a` | `0xb42`..`0xb44` | `PRM_setting_exposure_index_base_iso_auto`/`low`/`high` |
| — | `0x3ab` | `PRM_HAITA_FEATURE_MANAGER_model_diff_setting_log_shooting` (the rule that omits `LS`) |
| — | `0x3aa` | `PRM_HAITA_FEATURE_MANAGER_menu_item_setting_base_sensitivity_general_shooting_mode` |

`PRM_FEATURE_MANAGER_menu_item` (getter `0x183ee0c`, table `0x37b7be8`) gives each product class its own menu
catalogue: `LS` is catalogue 0, `LAX` 1, `ALCIN_UUD` 2 (*pinned*). The Log Shooting code, the EI sequences and the Cine
EI base-ISO icons ship in 6.02 (*pinned*: `set_log_shooting`, `FUNC_exposure_index_base_iso_low_next_seq`,
`No1148_CineEIBaseISO`).

**Wildcard's steps and the A7 IV counterpart:**

| Wildcard step (a6700 2.00) | What it gates | Kind | A7 IV 6.02 counterpart |
| --- | --- | --- | --- |
| Step 0 `step0_disp` (1 byte, 0→1) | a display flag; its reader is not named in Wildcard's sources | data | not found yet |
| Layer 1 `l1_0506`..`l1_050a` (5 bytes, 0→1, stride 8) | support seeds for Base ISO, Switch EI, EI Auto/Low/High, copied into a live support map at boot | data | ids known (above); seed table not found yet. Two pid-keyed tables that hold `0xb42`..`0xb44` (`0x4ad5378`, `0x4ae3f50`) hold non-zero values for them, so neither is the 0-valued seed |
| Layer 2 `l2_quick`, `l2_cine_ei` (2 bytes, 0→1) | value support for Log Shooting values 2 (Cine EI Quick) and 3 (Cine EI) | data | id `0x3a3`; table not found yet |
| Layer 5 / 5c `l5_*`, `l5c_*` (7 leaf + 51 row bytes, 0→1) | per-product menu permission bytes on the Log Shooting, Base ISO, Switch EI and EI Auto/Low/High leaves and their rows | data | same mechanism as method 17's map (`LS` column: leaf +0x52, row +0x6a); these leaves not found yet. `LS` has its own catalogue 0, so the leaves may not be reachable from it at all |
| `def_*` (6 bytes) | compiled defaults for Base ISO, Switch EI, EI Auto/Low/High and the HIGH base ISO, set to FX30-valid values | data | not found yet; the values are a product call (which base ISOs) |
| Step 2 (58 counter/flag pairs, decrement by 1) | the exclusion manager's live state from the HAITA rules, counted at boot | runtime state | the A7 IV gate is the HAITA rule `0x3ab` (omits `LS`). Its rule rows are not decoded yet. If they are data and `cine_ei.so` runs before the exclusion manager counts them, editing the rule replaces Wildcard's counter surgery; neither is verified |
| Layer 3 PRM `0x2bd` (read only) | a per-product handler pointer (LAX's handler checked, never written) | data (pointer) | not found yet; Wildcard leaves it unwritten |
| Step 3 (`.bss` HIGH base ISO anchor 26→19) | the HIGH base ISO value (12800 → 2500) | runtime state | out of scope: sensor base-ISO behaviour |
| Step 4 `step4_title_*` (4 instructions) | menu titles: loads replaced by constants | code | not patched (decision: no code patches) |
| Step 5 `step5_1575_*`, `step5_set2500` (3 instructions + 20 bytes) | the HIGH base ISO forced to 2500 | code | not patched; out of scope (base ISO) |
| Step 6 `step6_iso_dial` (1 branch target) | the ISO dial's handler | code | not patched |
| Steps 7–8 | skipped by Wildcard (experimental) | — | — |

**Rule `0x3ab` (part 2).** A 16-byte-stride table at `0x5164e60` (a relocated pointer and two u32 ids per record)
holds `0x3ab` next to `0x3a3` (`PRM_setting_log_shooting`) at `0x5164e98`, between the relocated pointers `0x5ab9df8`
(`0x5164e90`) and `0x5ab9e20` (`0x5164ea0`) (*pinned*). Its neighbours pair a `FUNC_*`/HAITA id with a HAITA rule, so
the record layout, and which pointer is `0x3ab`'s rule body, are not settled. `0x5ab9df8` points to two pointer +
count arrays (`0x51c7a10`, `0x51d9720`): data in the file, so the rows themselves could be edited in RAM.

**Timing (part 2).** The A7 IV runs the same `exclusion/exclusion_manager.cpp` (`init()`, `set_inh_status()`,
`notify_inh_status()`; *pinned*) that Wildcard works around on the a6700. Wildcard's notes
(`a6700_cine_ei_ram.c:6, 273-274, 285-288`) say the model-difference rules are counted into that manager **at boot**
(a +1 per excluded pair), that injecting a rule mid-boot without those increments underflows
`exclusion_manager.cpp:1599`, and so it never writes the model-difference rule (its Layer 3) and instead decrements
58 live counters and clears their flags. Its Layer 1/2 support flags are likewise found in live `unordered_map` nodes
on the heap (`umap_find_node`), not in the file. If the A7 IV behaves the same, a module that runs after the card
mounts cannot lift rule `0x3ab` by editing its rows; it would have to edit the exclusion manager's live counters,
which are runtime state (no stock bytes to check). This is now confirmed on the A7 IV by disassembly: see
"Premise (part 3)" below.

**Menu leaves (part 2, not pinned).** A structural scan (a relocated row pointer at leaf +0x58, the row count at
+0x54, rows of stride `0x80` whose +0x38 equals the leaf's +0x64, row id at +0 = +4) finds 878 leaves in stock 6.02.
None has 18 rows (the a6700's EI Auto item has 18). The Log Shooting, Base ISO, Switch EI and EI leaves are not
identified: the leaf's +0x64 id is not a `PRM_*` id, and titles are text ids only.

**Premise (part 3) — settled on the Mac by disassembly. The premise FAILS: the Log Shooting gate is boot-time
runtime state, not data a card module can edit after mount.** Verified in stock 6.02's `appFw.so`
(*pinned*, `tests/test_cine_ei_map.py`):

- *Record layout.* The model-difference registry is a generated array of 214545 16-byte records at
  `0x51600d0`..`0x54a61e0`: a relocated body pointer at +0, the rule id at +8, the target parameter id at +12. Log
  Shooting's record is `0x5164e90` = `{body 0x5ab9df8, rule 0x3ab, param 0x3a3}`. The record's own +0 pointer
  (`0x5ab9df8`) is its body; `0x5164ea0`'s pointer is the *next* record's body. The body `0x5ab9df8` is a
  `{begin 0x51c7a10, end 0x51d9720}` range — an array of 16-byte condition records (data in the file). There is no
  single "LS excluded" flag in these bytes to flip.
- *How the gate is realised.* `exclusion::exclusion_manager::set_inh_status` (`0x24d0514`, reached from the string at
  `0x4388a18`) keeps a per-`param_and_value_id` inhibit **counter** in `.bss` at `0x7f90128` (`adrp x19,0x7f90000` at
  `0x24d052c`; `add x19,x19,#0x128` at `0x24d0538`). Inhibit raises the counter (`ldr/add #1/str` at
  `0x24d053c`–`0x24d0548`); clearing lowers it (`sub #1` at `0x24d0578`) and a negative result trips the underflow
  assert at `exclusion/exclusion_manager.cpp:1816` (`tbz w2,#31` at `0x24d0580`; `mov w1,#0x718` at `0x24d0594`).
  This is the A7 IV twin of the a6700's `exclusion_manager.cpp:1599` guard that Wildcard works around.
- *Why data-after-mount cannot lift it.* `0x7f90128` is in `.bss` (a `PT_LOAD` covers it in memsz but not filesz —
  **no stock bytes exist for it**). The LS-class exclusion from rule `0x3ab` is applied to this counter once, when the
  model / feature-manager parameter is established at boot; that parameter does not change afterwards. Queries read
  the live counter (and condition-list state), not the file rule rows, so editing `0x5ab9df8`'s rows after the card
  mounts changes nothing. `init()` (`0x24d2118`) builds the 4402-entry per-parameter value array at `0x7fac268`;
  `run_exclusion()` (`0x24d2718`, takes the value stocker) iterates that live array on each change and adjusts the
  counters through `set_inh_status` — it never re-reads the registry to re-derive the model-difference contribution.

The only in-RAM way to lift the gate is to write the live `.bss`/heap counter (Wildcard's a6700 route: decrement the
exclusion manager's counters), which is runtime state with no stock "old bytes" to check. Because the brief's build
condition ("every gate is data and changeable after mount") is not met, no data-only `cine_ei.so` is built; see the
Decision in `plans/card-loader.decisions.tsv`.

**Not established yet:** the exact boot call site that first increments rule `0x3ab`'s counter (the architecture is
proven regardless: the gate is a `.bss` counter, not file data); which menu leaves are Log Shooting's, Base ISO's and
the EI items'; the base-ISO value defaults (a product call).

## Route A (data patches after mount): parked

Parked by the proof in "Premise (part 3)" above, pinned in `tests/test_cine_ei_map.py`: the gate is the exclusion
manager's per-`param_and_value_id` inhibit counter in `.bss` (`0x7f90128`), raised once at boot and lowered only
through `set_inh_status` (`0x24d0514`, underflow assert at `exclusion_manager.cpp:1816`). No file byte edited after
the card mounts reaches it.

## Route B (runtime state): probe first, then enable

Two modules, pinned in `native/card-loader/layout.json` after `dci.so` (probe first). Both are built from
`native/card-loader/modules/cine_ei/`; `cine_ei_module.h` is generated by `a7m4/cine_ei_module.py`, which decodes
both `.bss` arrays from Sony's own instructions:

- counters: `adrp x19, 0x7f90000` / `add x19, x19, #0x128` in `set_inh_status`, and `init`'s `memset` of `0x1c13c`
  bytes: 28751 `u32` counters, indexed by `param_and_value_id`;
- values: `adrp x21, 0x7fac000` / `add x19, x21, #0x268` in `init`: 4402 entries of `0x18` bytes, one per parameter.

Both modules first check six guards, 138 words, against stock 6.02's: `set_inh_status` (42 words) and
`notify_inh_status` (42), the manager instance's `adrp` and `ldr` (1 + 1), and `init`'s 46 + 6 (every word the
addresses and sizes come from). On a mismatch they read nothing from `.bss`.

**`cine_ei_probe.so`** is read only: no `memory_patch`, no call into Sony's code, no CP access. Its card directory
`pilot/modules/cine_ei_probe/` gets:

- `module.log`: appFw.so's load base, the guard result, `counters … nonzero=N max=M at id I fingerprint=F` (FNV-1a 64 over
  the counter array) and the value-array entry of Log Shooting (`0x3a3`), Base ISO (`0x3a9`), EI Auto/Low/High
  (`0xb42`..`0xb44`) and Switch EI (`0xb45`), then `result=ok`;
- `counters.bin` (115004 bytes) and `values.bin` (105648 bytes): both arrays as read.

**The `(parameter, value) → param_and_value_id` mapping (pinned).** The generated `PRM_*`/`VAL_*` name array at
`0x575dfe0` resolves value nodes as well as parameters, and the type table `[0x5a27710]` (`0x43a3e88`, `{kind, value}`
per id) tags each. Log Shooting's own value nodes are ids **11948** (`VAL_setting_log_shooting_LOG_SHOOTING_OFF`,
kind 4 value 0), **11949** (`…_FLEXIBLE_ISO`, value 1), **11950** (`…_CINE_EI_QUICK`, value 2) and **11951**
(`…_CINE_EI`, value 3). `set_inh_status`'s inhibit counter is indexed by that value-node id (`0x7f90128` + 4 × id),
so lifting the LS-class gate means lowering the counters of ids 11949/11950/11951. This matches the a6700, where
Wildcard's step 2 pairs for Log Shooting `0x467` are ids 9713 and 9714 — the two excluded values there (Cine EI Quick
and Cine EI); the A7 IV omits all of Log Shooting, so values 1–3 are excluded. `tests/test_cine_ei_module.py` derives
the three ids from the file.

**The exclusion_manager instance (pinned).** `set_inh_status` needs the live manager object for its listener notify.
`run_exclusion` reaches it as `adrp x24, 0x7fc6000` (`0x252fb88`) + `ldr x0, [x24, #0xaf8]` (`0x252fc34`), so the
instance pointer is at appFw.so `.bss` **`0x7fc6af8`** (load-base relative). Both load words are guarded, so the module
only trusts the slot on a build whose code still computes it.

**`cine_ei.so`** is opt-in; once confirmed it lowers the counters:

1. `pilot/modules/cine_ei/enable` must hold exactly `on` (blanks around trimmed), or it logs `result=off`.
2. An armed `pilot/modules/cine_ei/fuse` means nothing runs.
3. `set_inh_status`'s, `notify_inh_status`'s, `init`'s and the manager-load words must be stock 6.02's, or nothing in
   `.bss` is read and nothing is written.
4. `pilot/modules/cine_ei/confirmed` must hold the fingerprint the probe printed for the same camera state.
5. The live exclusion_manager instance (`0x7fc6af8`) must be set, and each target counter must read in range — ≥ 1
   (so a lower can't underflow) and ≤ `CINE_EI_MAX_INHIBIT` (26, the model-difference registry records that target
   Log Shooting). Then it arms the fuse and lowers each counter by exactly 1 through Sony's own `set_inh_status(clear)`
   (`src = target`, so its 1 → 0 transition notifies listeners as Sony's does), re-reads to require `before − 1`, and
   on any mismatch stops with `result=failed` and the fuse left armed. On success it clears the fuse. It never
   `memory_patch`es: the only write is through `set_inh_status`.

**The write step is off in this build.** Sony's own path into the exclusion code (`0x252fb04`) first takes an
app-wide lock (`0x2ee71e8`, released through `0x2ee6ec4`) before it reaches the exclusion manager, so a
`set_inh_status` call from the loader without that lock could race Sony's own exclusion updates. How a module takes
that lock is not settled yet (a Decision in `plans/card-loader.decisions.tsv`), so `cine_ei.so` (`CINE_EI_WRITE_STEP`
0) runs the read-only checks of steps 1–5 and then logs `result=refused: write step disabled until the camera run
settles the exclusion lock; nothing written`: no fuse, no call into Sony's code. The write path stays built and tested
on the host (`-DCINE_EI_WRITE_STEP=1` in `tests/test_cine_ei_module.py`); the probe is unchanged.

**On the camera (in this order):**

1. Card with the loader and both modules; leave `cine_ei/enable` absent. Boot, wait for the loader, power off.
2. Send back `pilot/modules/cine_ei_probe/` (`module.log`, `counters.bin`, `values.bin`) and
   `pilot/modules/cine_ei/module.log`
   (`result=off` expected). Expected: `guards ok`, a non-zero counter count, and the camera behaves as stock. Check
   that `counters.bin` holds ≥ 1 at ids 11949/11950/11951 (the write targets).
3. Write `on` to `cine_ei/enable` and the probe's counter fingerprint to `cine_ei/confirmed`, boot and wait for the
   loader; **don't power off**. In this build `cine_ei/module.log` ends with `result=refused: write step disabled …`
   and steps 4–6 don't apply yet. With the write step on, it shows each target `lowered … counter N -> N-1` and
   `result=ok`.
4. The change is live at once, so check in the **same session**, with no restart: Log Shooting Setting should offer
   Flexible ISO / Cine EI Quick / Cine EI. A restart drops the change (the counters are `.bss`, rebuilt every boot).
   The next boot lowers them again only if the whole counter array still matches `confirmed`, and choosing a Log
   Shooting value may itself change that array, so after a restart expect `confirmed` to need the probe's new
   fingerprint.
5. Before removing the card or the `enable` file, set Log Shooting Setting back to **Off**. The setting
   (`0x02cf1443`) is saved and kept across cold boots (`sony-a7iv-feature-research/docs/LUT.md`, "camera accepts
   `0x02cf1443=01`, saves it, and retains it across a cold boot"), so otherwise the stock camera keeps a Log Shooting
   value its gate omits. This repo has no tool that writes `0x02cf1443` back, so use the menu.
6. The fuse only covers the write itself: it is armed while the three counters are lowered and cleared on
   `result=ok`, so it does not cover a crash or reset later in that session. If the camera resets or hangs after
   `result=ok`, remove the card or delete `cine_ei/enable` before the next boot. Otherwise that boot lowers the
   counters again if the fingerprint still matches.

## Questions for its planning round

- Which gates the A7 IV needs lifted: the product-class rule, menu permissions, ISO pairs, and whether the sensor
  processor side (base ISO switching) needs changes beyond `appFw.so`.
- Whether Flexible ISO comes first as the smaller step.
- Which base ISO values and LUTs the first version carries.

## Checks to prove (draft)

- On the camera: Log Shooting Setting shows Cine EI and Cine EI Quick; recording at a fixed base ISO with the
  exposure index changing only the monitor; metadata carries the EI; with the module off or the card out the camera
  behaves as stock.
