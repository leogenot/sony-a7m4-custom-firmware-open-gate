/*
 * A7 IV card-loader start-up island (plans/card-loader.md, milestone M1).
 * GPL-3.0-only. Original work; not from Pilot.
 *
 * compose_hook() replaces DT_INIT's closing `ldp x29, x30, [sp], #0x10` at 0x1714d54
 * with a B to island_entry here, placed in the zero bytes after appFw.so's first code
 * segment (VA 0x50bba58). The island loads the resident loader and then runs the exact
 * instruction it displaced, so DT_INIT returns as before.
 *
 * It saves nothing: at the epilogue the only registers live for DT_INIT's caller are
 * x29/x30 (the `ldp` below restores both) and the callee-saved x19..x28 (untouched here,
 * and dlopen preserves them per AAPCS). sp stays 16-byte aligned for the call. x0/x1 are
 * scratch, and DT_INIT's return value is ignored by the dynamic loader.
 *
 * dlopen_stub (appFw.so's PLT thunk for dlopen, VA 0x1716310) and the island VA are
 * supplied by the linker script a7m4/card_loader.py generates.
 */
	.text
	.globl island_entry
	.type island_entry, %function
island_entry:
	adr	x0, pilot_so_path	/* "/usr/lib/pilot.so" (PC-relative, within the island) */
	mov	x1, #0x102		/* RTLD_NOW | RTLD_GLOBAL */
	bl	dlopen_stub		/* result in x0 is deliberately ignored */
	ldp	x29, x30, [sp], #0x10	/* the displaced DT_INIT epilogue */
	ret
	.size island_entry, . - island_entry

pilot_so_path:
	.asciz "/usr/lib/pilot.so"
