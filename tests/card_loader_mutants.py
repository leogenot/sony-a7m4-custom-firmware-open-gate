"""Shows each card-loader hardening test can fail: break the loader on purpose, run the test, expect a failure.

    python tests/card_loader_mutants.py            # every source mutant (host C compiler only)
    python tests/card_loader_mutants.py --list     # the mutant table
    python tests/card_loader_mutants.py M05 M12    # chosen mutants

Each source mutant copies native/card-loader to a temporary folder, makes one textual change, and runs the tests that
must catch it with CL_NATIVE_DIR pointing at the copy. A mutant "survives" when every one of its tests still passes;
the script exits 1 if any mutant survives, or if a mutant no longer applies (the code it breaks has moved).

The island, ELF and package checks build from the pinned sources, so they are not source mutants here; their
failing counterparts (mutating the built bytes instead) are listed in ARTIFACT_MUTANTS below.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native/card-loader"
HARDENING = "tests/test_card_loader_hardening.py"

# id: (file, old text, new text, what it breaks, pytest -k expression over the hardening tests)
MUTANTS = {
    "M01": ("pilot_module_dir.c", "    if (!below_card_root(path)) {", "    if (!below_card_root(path) && 0) {",
            "folders may be created on a card without /pilot", "swapped"),
    "M02": ("pilot_fsys.c", "(size_t)(end - (const unsigned char *)name));",
            "(size_t)(end - (const unsigned char *)name) + 1);",
            "the FILEINFO name scan may read past its buffer", "fileinfo"),
    "M03": ("pilot_fsys.c", "if (!directory && nul && nul != name) {",
            "if (!directory && nul && nul != name && nul - name < 64) {",
            "long names are dropped without a log line", "odd_long"),
    "M04": ("pilot_entry.c", "    errno = saved_errno;\n", "",
            "the constructor leaks errno", "returns_at_once"),
    "M05": ("pilot_api.c", "    PilotStatus status = pilot_fuse_append(&module->fuse, PILOT_FUSE_STATE_ARMED);",
            "    PilotStatus status = PILOT_STATUS_OK;",
            "module code runs without an ARMED record", "power_cut or each_start_up or dies_in"),
    "M06": ("pilot_fuse.c", "        if (newest) *latest_out = state;",
            "        if (newest) *latest_out = state == PILOT_FUSE_STATE_INVALID ? PILOT_FUSE_STATE_NONE : state;",
            "a torn or unreadable last record reads as no record",
            "cut_at_every_byte or damaged_guard or guard_file_readers"),
    "M07": ("pilot_modules.c", "    if (latest == PILOT_FUSE_STATE_ARMED) {", "    if (0) {",
            "a crash in a guarded window is never tripped", "each_start_up or dies_in or later_boot"),
    "M08": ("pilot_memory.c", "        if (write_site(&sites[count], patches[count].expected,\n"
            "                       patches[count].length) != WRITE_OK)",
            "        if (0)", "rollback restores nothing", "every_protect_failure"),
    "M09": ("pilot_memory.c", "            result = PILOT_STATUS_CONFLICT;   /* nothing written yet */",
            "            (void)0;", "old bytes are not checked before writing", "same_bytes or every_protect_failure"),
    "M10": ("pilot_api.c", "    if (status != PILOT_STATUS_OK) {\n        /* Without a durable ARMED record",
            "    if (0) {\n        /* Without a durable ARMED record",
            "a module runs when its ARMED write failed", "full_card or write_protected or pulled"),
    "M11": ("pilot_entry.c", "    return status == 0;\n}\n\nstatic void write_loader_txt",
            "    return 1;\n}\n\nstatic void write_loader_txt",
            "any mounted card is claimed", "only_the_late_one"),
    "M12": ("pilot_entry.c", "round < PILOT_PORT_POLL_ROUNDS;", "round < PILOT_PORT_POLL_ROUNDS * 2u;",
            "the poll window is longer than configured", "no_card_polls or mounts_late"),
    "M13": ("pilot_entry.c", "    pilot_set_feature_state(marker_state == 0);",
            "    marker_state = 0;\n    pilot_set_feature_state(1);",
            "pilot/disable is ignored", "disable_marker"),
    "M14": ("pilot_modules.c", "    if (length > PILOT_MODULE_MAX_TOTAL_BYTES - *total_bytes) {", "    if (0) {",
            "the 8 MiB total trusts the listed size", "8_mib"),
    "M15": ("pilot_modules.c", "    if (item->size > PILOT_MODULE_MAX_BYTES ||\n"
            "        item->size > PILOT_MODULE_MAX_TOTAL_BYTES - *total_bytes) {",
            "    if (0) {", "big files are read before the size limits are checked", "8_mib or limits_before"),
    "M16": ("pilot_modules.c", "    if (!reason && meta_status != PILOT_STATUS_OK)\n"
            "        reason = meta_status == PILOT_STATUS_NOT_FOUND ? \"meta_missing\" : \"meta_invalid\";\n"
            "    if (!reason) reason = pilot_meta_check(&header, id);",
            "    if (!reason && meta_status == PILOT_STATUS_OK) reason = pilot_meta_check(&header, id);",
            "a file without .pilot.meta reaches dlopen", "zero_length"),
    "M17": ("pilot_meta.c", "        if (le32(section + 4) == ELF_SHT_NOBITS || !in_bounds(offset, size, length))",
            "        if (le32(section + 4) == ELF_SHT_NOBITS)", "the .pilot.meta section is not bounds-checked",
            "meta_reader"),
    "M18": ("pilot_fuse.c", "    if (!valid_token(text, length)) return PILOT_STATUS_INVALID_ARGUMENT;", "",
            "any retry file content becomes a token", "guard_file_readers"),
    "M19": ("pilot_api.c", "    if (pilot_guard_begin(&module->api) != PILOT_STATUS_OK)\n"
            "        return PILOT_STATUS_DISABLED;\n    PilotStatus status = work(context);\n"
            "    pilot_guard_end(&module->api);",
            "    PilotStatus status = work(context);", "guard->run runs work unguarded", "arrives"),
    "M20": ("pilot_fsys.c", "    char line[768];", "    char line[8192];",
            "a loader frame grows past 4 KiB", "thread_s_stack"),
    "M21": ("pilot_fuse.c", "        if (!line_start) return PILOT_STATUS_OK;\n        line_end = line_start - 1;",
            "        return PILOT_STATUS_OK;",
            "a torn last record forgets the spent retry token", "used_retry_token"),
    "M22": ("pilot_modules.c", "        if (token[0]) memcpy(fuse->token, token, sizeof(fuse->token));\n", "",
            "a retry token written while healthy stays unspent", "written_while_healthy"),
}

# Checks that build from the pinned sources (their failure was shown by mutating the built bytes instead):
ARTIFACT_MUTANTS = {
    "island": "the composed appFw.so island with the displaced ldp dropped, its writeback removed, x1 changed, the "
              "path address shifted, or sp moved before the call: each fails test_the_island_returns_to_ld_so_...",
    "elf": "the import check with libpthread left out of the stock export set fails; the stack check fails on a "
           "loader whose PT_GNU_STACK is flipped to RWX; the NEEDED check fails on an appFw.so without libdl.so.2",
    "barrier": "test_the_loader_publishes_patched_code_with_the_full_cache_barrier_sequence failed on the build "
               "that still used Zig 0.15.2's __clear_cache (commit 2cb1334, a strict xfail)",
    "package": "a flipped TAR header byte in the built plaintext fails test_build_every_plaintext_byte_...",
}


def run(mutant_id, python):
    file, old, new, what, expression = MUTANTS[mutant_id]
    with tempfile.TemporaryDirectory(prefix=f"cl-{mutant_id}-") as temp:
        copy = Path(temp) / "card-loader"
        shutil.copytree(NATIVE, copy)
        source = copy / file
        text = source.read_text()
        if text.count(old) != 1:
            return "STALE", f"{file}: the text to break is not there exactly once"
        source.write_text(text.replace(old, new))
        done = subprocess.run([python, "-m", "pytest", "-q", "-rf", "-p", "no:cacheprovider", HARDENING,
                               "-k", expression], cwd=ROOT, capture_output=True, text=True,
                              env={**os.environ, "CL_NATIVE_DIR": str(copy)})
        lines = done.stdout.strip().splitlines() or ["(no output)"]
        failed = {line.split("::", 1)[1].split(" ", 1)[0].split("[", 1)[0]
                  for line in lines if line.startswith("FAILED ")}
        if done.returncode == 5:
            return "STALE", f"no test matches -k {expression!r}", failed
        if done.returncode == 0:
            return "SURVIVED", lines[-1], failed
        if " failed" not in lines[-1]:
            return "ERROR", lines[-1], failed
        return "killed", lines[-1], failed


def hardening_tests(python):
    done = subprocess.run([python, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider", HARDENING],
                          cwd=ROOT, capture_output=True, text=True)
    return {line.split("::", 1)[1].split("[", 1)[0] for line in done.stdout.splitlines() if "::" in line}


def main(argv):
    if "--list" in argv:
        for key, (file, _, _, what, expression) in MUTANTS.items():
            print(f"{key} {file}: {what}  [-k {expression}]")
        return 0
    chosen = [a for a in argv if a in MUTANTS] or list(MUTANTS)
    bad, caught = 0, set()
    for key in chosen:
        verdict, detail, failed = run(key, sys.executable)
        bad += verdict != "killed"
        caught |= failed
        print(f"{key} {verdict:8} {MUTANTS[key][3]} -> {detail}; failed: {', '.join(sorted(failed))}", flush=True)
    if chosen == list(MUTANTS):
        # Every hardening test must fail on some mutant, or be covered by an ARTIFACT_MUTANTS note.
        artifact = {"test_the_island_returns_to_ld_so_exactly_as_stock_dt_init_does",
                    "test_the_island_sits_inside_the_executable_segment_it_extends",
                    "test_every_import_of_the_loader_and_modules_exists_in_stock_6_02_glibc",
                    "test_the_loader_and_modules_have_no_executable_stack_tls_textrel_or_extra_constructors",
                    "test_stock_appfw_already_loads_every_library_the_loader_needs",
                    "test_the_loader_publishes_patched_code_with_the_full_cache_barrier_sequence"}
        never = sorted(hardening_tests(sys.executable) - caught - artifact)
        print("tests no mutant failed:", ", ".join(never) or "none")
        bad += len(never)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
