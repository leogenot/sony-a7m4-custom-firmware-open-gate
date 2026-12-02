# Method 19: Cine EI and Cine EI Quick as a card module (milestone M5, not started)

Part of the card-loader plan (`sony-a7iv-workspace/plans/card-loader.md`). Built on methods 15–18. **Nothing here is
built yet, and it is research-grade:** whether the A7 IV can run Sony's Cine EI at all is unproven. It gets its own
planning round (scope, then interfaces) before any code.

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

## Questions for its planning round

- Which gates the A7 IV needs lifted: the product-class rule, menu permissions, ISO pairs, and whether the sensor
  processor side (base ISO switching) needs changes beyond `appFw.so`.
- Whether Flexible ISO comes first as the smaller step.
- Which base ISO values and LUTs the first version carries.

## Checks to prove (draft)

- On the camera: Log Shooting Setting shows Cine EI and Cine EI Quick; recording at a fixed base ISO with the
  exposure index changing only the monitor; metadata carries the EI; with the module off or the card out the camera
  behaves as stock.
