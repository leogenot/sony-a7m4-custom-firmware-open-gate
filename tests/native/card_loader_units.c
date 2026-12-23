/*
 * Sanitizer fuzz and exhaustive checks for the card loader's parsers and patch_set
 * (tests/test_card_loader_hardening.py). GPL-3.0-only.
 *
 * Built with -fsanitize=address,undefined against the loader sources; pilot_memory.c is
 * included here so each case can reset its cold-start latch. Every mode prints
 * "ok <mode> cases=<n>" and exits 0, or prints the failing case and exits 1; a sanitizer
 * report aborts the run.
 *
 *   card_loader_units list <iterations> <seed>      hostile FILEINFO from FindFirst/FindNext
 *   card_loader_units meta <iterations> <seed> <file>...   mutated module files
 *   card_loader_units fuse <iterations> <seed>      mutated fuse.log tails
 *   card_loader_units retry <iterations> <seed>     mutated retry tokens
 *   card_loader_units patch <iterations> <seed>     random patch sets and protect faults
 *   card_loader_units patch-exhaustive              every protect-failure pattern, 3 patches
 */
#define _GNU_SOURCE
#include "pilot_memory.c"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static uint64_t rng_state;

static uint64_t rng(void)
{
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 7;
    rng_state ^= rng_state << 17;
    return rng_state;
}

static size_t below(size_t n) { return n ? (size_t)(rng() % n) : 0; }

static int fail(const char *mode, unsigned long index, const char *what)
{
    printf("FAIL %s case=%lu %s\n", mode, index, what);
    return 1;
}

/* ---- an in-memory Fsys: one file, `g_file` ------------------------------------------ */

static unsigned char g_file[8192];
static size_t g_file_length;
static int g_file_present;
static size_t g_cursor;
static int g_handle_token;

static int mem_open(const char *path, void **handle_out, int flags)
{
    (void)path; (void)flags;
    if (!g_file_present) return (int)0x80000051u;
    g_cursor = 0;
    *handle_out = &g_handle_token;
    return 0;
}

static int mem_read(void *handle, void *buffer, size_t length)
{
    (void)handle;
    size_t left = g_file_length - g_cursor;
    size_t count = length < left ? length : left;
    if (count > 61) count = 61 + below(count - 61);   /* short reads too */
    memcpy(buffer, g_file + g_cursor, count);
    g_cursor += count;
    return (int)count;
}

static int mem_seek(void *handle, int64_t offset, int whence, int64_t *position_out)
{
    (void)handle;
    int64_t base = whence == 2 ? (int64_t)g_file_length : whence == 0 ? 0 : (int64_t)g_cursor;
    int64_t position = base + offset;
    if (position < 0 || position > (int64_t)g_file_length) return -1;
    g_cursor = (size_t)position;
    if (position_out) *position_out = position;
    return 0;
}

static int mem_close(void *handle) { (void)handle; return 0; }
static int mem_zero(void) { return 0; }

static void mem_install(void)
{
    memset(&g_pilot.fsys, 0, sizeof(g_pilot.fsys));
    g_pilot.fsys.open_file = mem_open;
    g_pilot.fsys.read_file = mem_read;
    g_pilot.fsys.seek_file = mem_seek;
    g_pilot.fsys.close_file = mem_close;
    g_pilot.fsys.pf2_errnum = mem_zero;
    g_pilot.fsys.pf2_inerrnum = mem_zero;
    g_pilot.drive_letter = 'B';
    g_pilot.optional_features_enabled = 1;
}

/* Byte-level mutations of `data` (capacity bytes); returns the new length. */
static size_t mutate(unsigned char *data, size_t length, size_t capacity)
{
    static const unsigned char interesting[] = {0, 1, 0x7f, 0x80, 0xff, '\n', '\r', ' ', '=', '-'};
    unsigned int rounds = 1 + (unsigned int)below(8);
    for (unsigned int r = 0; r < rounds; ++r) {
        switch (below(7)) {
        case 0: if (length) data[below(length)] ^= (unsigned char)(1u << below(8)); break;
        case 1: if (length) data[below(length)] = interesting[below(sizeof interesting)]; break;
        case 2: length = below(length + 1); break;
        case 3:
            if (length < capacity) {
                size_t at = below(length + 1);
                memmove(data + at + 1, data + at, length - at);
                data[at] = (unsigned char)rng();
                ++length;
            }
            break;
        case 4:
            if (length) {
                size_t at = below(length);
                memmove(data + at, data + at + 1, length - at - 1);
                --length;
            }
            break;
        case 5:
            if (length >= 8) {   /* overwrite a 1/2/4/8-byte field with an extreme value */
                size_t width = (size_t)1 << below(4);
                size_t at = below(length - width + 1);
                uint64_t value = below(2) ? UINT64_MAX - below(4) : below(0x100);
                memcpy(data + at, &value, width);
            }
            break;
        default:
            if (length && length < capacity) {   /* duplicate a chunk */
                size_t from = below(length), chunk = 1 + below(length - from);
                if (chunk > capacity - length) chunk = capacity - length;
                memmove(data + from + chunk, data + from, length - from);
                length += chunk;
            }
        }
    }
    return length;
}

/* ---- list: hostile FILEINFO --------------------------------------------------------- */

static unsigned int g_list_entries;

static int list_fill(void *fileinfo)
{
    unsigned char *info = fileinfo;
    if (!g_list_entries--) return below(4) ? PILOT_PORT_FIND_END : (int)rng();
    for (size_t i = 0; i < PILOT_PORT_FILEINFO_BYTES; ++i) info[i] = (unsigned char)rng();
    if (below(3)) {   /* a NUL somewhere, or none at all */
        info[below(PILOT_PORT_FILEINFO_BYTES)] = 0;
    }
    const unsigned char *name;
    switch (below(5)) {
    case 0: name = info + PILOT_PORT_FILEINFO_BYTES - 1 - below(80); break;   /* near the end */
    case 1: name = info + 0x30 + below(0x200); break;
    case 2: name = 0; break;
    case 3: name = info + PILOT_PORT_FILEINFO_BYTES + below(64); break;       /* just outside */
    default: name = info + below(PILOT_PORT_FILEINFO_BYTES); break;
    }
    memcpy(info, &name, sizeof(name));
    return 0;
}

static int list_first(const char *pattern, int attributes, void *fileinfo)
{
    (void)pattern; (void)attributes;
    return list_fill(fileinfo);
}

static int list_next(void *fileinfo) { return list_fill(fileinfo); }

static int list_visit(const struct pilot_dir_entry *entry, void *context)
{
    unsigned long *seen = context;
    ++*seen;
    size_t length = strlen(entry->name);   /* must be a terminated string */
    return length == 0;                    /* never: the loader skips empty names */
}

static int run_list(unsigned long iterations)
{
    struct pilot_fsys_api api = {0};
    api.find_first = list_first;
    api.find_next = list_next;
    for (unsigned long i = 0; i < iterations; ++i) {
        g_list_entries = (unsigned int)below(12);
        unsigned long seen = 0;
        (void)pilot_fsys_list(&api, "B:/pilot/*", list_visit, &seen);
    }
    printf("ok list cases=%lu\n", iterations);
    return 0;
}

/* ---- meta: mutated module files ----------------------------------------------------- */

static int run_meta(unsigned long iterations, int seeds, char **paths)
{
    static unsigned char seed_data[8][PILOT_MODULE_MAX_BYTES];
    size_t seed_length[8] = {0};
    if (seeds < 1 || seeds > 8) return fail("meta", 0, "need 1..8 seed files");
    for (int s = 0; s < seeds; ++s) {
        FILE *file = fopen(paths[s], "rb");
        if (!file) return fail("meta", 0, paths[s]);
        seed_length[s] = fread(seed_data[s], 1, sizeof seed_data[s], file);
        fclose(file);
    }
    unsigned char *data = malloc(PILOT_MODULE_MAX_BYTES);
    unsigned long found = 0;
    for (unsigned long i = 0; i < iterations; ++i) {
        size_t s = below((size_t)seeds);
        size_t length = seed_length[s];
        memcpy(data, seed_data[s], length);
        length = mutate(data, length, PILOT_MODULE_MAX_BYTES);
        /* Exact-size heap copy so ASan sees any read past the file's end. */
        unsigned char *exact = malloc(length ? length : 1);
        memcpy(exact, data, length);
        PilotMetaHeader header;
        if (pilot_meta_find(exact, length, &header) == PILOT_STATUS_OK) {
            ++found;
            if (header.json_length > length) {
                free(exact);
                return fail("meta", i, "json_length past the file");
            }
            (void)pilot_meta_check(&header, "hello");
        }
        free(exact);
    }
    free(data);
    printf("ok meta cases=%lu found=%lu\n", iterations, found);
    return 0;
}

/* ---- fuse and retry: mutated guard files -------------------------------------------- */

static const char k_history[] =
    "PILOT_FUSE state=ARMED retry=- so=0123456789abcdef\n"
    "PILOT_FUSE state=COMPLETE retry=- so=0123456789abcdef\n"
    "PILOT_FUSE state=TRIPPED retry=- so=0123456789abcdef\n"
    "PILOT_FUSE state=RETRY retry=00000000000000aa so=0123456789abcdef\n";

static int token_ok(const char *token)
{
    size_t length = strnlen(token, PILOT_TOKEN_CHARS + 1);
    if (length != 0 && length != PILOT_TOKEN_CHARS) return 0;
    for (size_t i = 0; i < length; ++i) {
        if (!strchr("0123456789abcdefABCDEF", token[i])) return 0;
    }
    return 1;
}

static int run_fuse(unsigned long iterations)
{
    mem_install();
    for (unsigned long i = 0; i < iterations; ++i) {
        g_file_present = below(16) != 0;
        size_t start = below(4) * 51;   /* begin at any record */
        g_file_length = sizeof(k_history) - 1 - start;
        memcpy(g_file, k_history + start, g_file_length);
        g_file_length = mutate(g_file, g_file_length, sizeof g_file);
        struct pilot_fuse fuse;
        enum pilot_fuse_state latest = PILOT_FUSE_STATE_NONE;
        PilotStatus status = pilot_fuse_open(&fuse, "hello", 1, &latest);
        if (status != PILOT_STATUS_OK) continue;
        if (latest > PILOT_FUSE_STATE_INVALID) return fail("fuse", i, "state out of range");
        if (!token_ok(fuse.token)) return fail("fuse", i, "bad token");
        if (latest == PILOT_FUSE_STATE_COMPLETE || latest == PILOT_FUSE_STATE_NONE) {
            /* Only a whole, newline-terminated COMPLETE record (or nothing) lets a module load. */
            if (latest == PILOT_FUSE_STATE_NONE && g_file_present && g_file_length)
                return fail("fuse", i, "a non-empty file read as NONE");
            if (latest == PILOT_FUSE_STATE_COMPLETE &&
                (!g_file_length || g_file[g_file_length - 1] != '\n'))
                return fail("fuse", i, "COMPLETE without a line end");
        }
    }
    printf("ok fuse cases=%lu\n", iterations);
    return 0;
}

static int run_retry(unsigned long iterations)
{
    mem_install();
    for (unsigned long i = 0; i < iterations; ++i) {
        g_file_present = below(8) != 0;
        static const char base[] = "0123456789abcdef\n";
        g_file_length = sizeof(base) - 1;
        memcpy(g_file, base, g_file_length);
        g_file_length = mutate(g_file, g_file_length, 200);
        char token[PILOT_TOKEN_CHARS + 1];
        memset(token, 'Z', sizeof token);
        PilotStatus status = pilot_fuse_read_retry("hello", token);
        if (!token_ok(token)) return fail("retry", i, "bad token");
        if (status != PILOT_STATUS_OK && token[0]) return fail("retry", i, "token on error");
    }
    printf("ok retry cases=%lu\n", iterations);
    return 0;
}

/* ---- patch_set -------------------------------------------------------------------- */

#define TARGET_PAGES 3u
static unsigned char *g_target[2];
static size_t g_page;
static int g_prot[2][TARGET_PAGES];
static unsigned long g_fail_mask;   /* bit k: the (k+1)th protect call fails */
static unsigned int g_protect_call;
static int g_libmpr_absent;

static uint64_t target_bytes(void) { return (uint64_t)g_page * TARGET_PAGES; }

PilotStatus pilot_target_locate(PilotTarget target, uint64_t elf_va, size_t length,
                                uintptr_t *address_out, struct pilot_segment *segment_out)
{
    if ((target != PILOT_TARGET_APPFW && target != PILOT_TARGET_LIBMPR) || !length)
        return PILOT_STATUS_INVALID_ARGUMENT;
    if (target == PILOT_TARGET_LIBMPR && g_libmpr_absent) return PILOT_STATUS_NOT_FOUND;
    if (elf_va > target_bytes() || length > target_bytes() - elf_va) return PILOT_STATUS_RANGE;
    *address_out = (uintptr_t)g_target[target] + (uintptr_t)elf_va;
    segment_out->start = (uintptr_t)g_target[target];
    segment_out->end = segment_out->start + (uintptr_t)target_bytes();
    segment_out->protection = PROT_READ | PROT_EXEC;
    return PILOT_STATUS_OK;
}

int pilot_target_protect(uintptr_t page_start, size_t length, int protection)
{
    unsigned int call = g_protect_call++;
    if (call < 64 && (g_fail_mask >> call) & 1u) return -1;
    for (int t = 0; t < 2; ++t) {
        uintptr_t base = (uintptr_t)g_target[t];
        for (size_t p = 0; p < TARGET_PAGES; ++p) {
            uintptr_t page = base + p * g_page;
            if (page >= page_start && page < page_start + length) g_prot[t][p] = protection;
        }
    }
    return 0;
}

static unsigned char stock_byte(int t, uint64_t va) { return (unsigned char)((va * 7u + 3u + (unsigned)t) & 0xffu); }

static void targets_reset(void)
{
    for (int t = 0; t < 2; ++t) {
        for (uint64_t va = 0; va < target_bytes(); ++va) g_target[t][va] = stock_byte(t, va);
        for (size_t p = 0; p < TARGET_PAGES; ++p) g_prot[t][p] = PROT_READ | PROT_EXEC;
    }
    cold_start_required = 0;
    g_protect_call = 0;
}

static int targets_stock(void)
{
    for (int t = 0; t < 2; ++t) {
        for (uint64_t va = 0; va < target_bytes(); ++va)
            if (g_target[t][va] != stock_byte(t, va)) return 0;
    }
    return 1;
}

static int targets_protected(void)
{
    for (int t = 0; t < 2; ++t) {
        for (size_t p = 0; p < TARGET_PAGES; ++p)
            if (g_prot[t][p] != (PROT_READ | PROT_EXEC)) return 0;
    }
    return 1;
}

struct patch_case {
    PilotPatch patches[6];
    unsigned char expected[6][PILOT_PATCH_MAX_BYTES + 1];
    unsigned char replacement[6][PILOT_PATCH_MAX_BYTES + 1];
    size_t count;
};

/* Checks one patch_set call against the all-or-nothing rule. */
static int check_patch(const char *mode, unsigned long index, struct patch_case *pc)
{
    PilotStatus status = g_pilot_memory_api.patch_set(&g_pilot_memory_api, pc->patches, pc->count);
    if (status == PILOT_STATUS_OK) {
        for (size_t i = 0; i < pc->count; ++i) {
            const PilotPatch *p = &pc->patches[i];
            if (memcmp(g_target[p->target] + p->elf_va, p->replacement, p->length) != 0)
                return fail(mode, index, "OK but a site is not patched");
        }
        if (!targets_protected()) return fail(mode, index, "OK but a page stayed writable");
        return 0;
    }
    if (status == PILOT_STATUS_COLD_START_REQUIRED) {
        if (!cold_start_required) return fail(mode, index, "COLD without the latch");
        if (g_pilot_memory_api.patch_set(&g_pilot_memory_api, pc->patches, pc->count) !=
            PILOT_STATUS_COLD_START_REQUIRED)
            return fail(mode, index, "the latch did not hold");
        return 0;
    }
    if (!targets_stock()) {
        char what[96];
        snprintf(what, sizeof what, "status %d left memory changed", (int)status);
        return fail(mode, index, what);
    }
    if (!targets_protected()) return fail(mode, index, "a failed set left a page writable");
    return 0;
}

static void random_case(struct patch_case *pc)
{
    pc->count = 1 + below(6);
    for (size_t i = 0; i < pc->count; ++i) {
        PilotPatch *p = &pc->patches[i];
        p->target = below(16) ? (PilotTarget)below(2) : (PilotTarget)(2 + below(3));
        p->length = below(16) ? 1 + below(16) : below(PILOT_PATCH_MAX_BYTES + 2);
        uint64_t span = target_bytes();
        switch (below(6)) {
        case 0: p->elf_va = g_page - below(8); break;                     /* across a page edge */
        case 1: p->elf_va = span - below(20); break;                      /* off the end */
        case 2: p->elf_va = UINT64_MAX - below(8); break;                 /* wraps */
        default: p->elf_va = below(span); break;                          /* any alignment */
        }
        size_t n = p->length <= PILOT_PATCH_MAX_BYTES ? p->length : 0;
        for (size_t b = 0; b < n; ++b) {
            int t = p->target == PILOT_TARGET_LIBMPR ? 1 : 0;
            pc->expected[i][b] = stock_byte(t, p->elf_va + b);
            pc->replacement[i][b] = (unsigned char)rng();
        }
        if (n && !below(10)) pc->expected[i][below(n)] ^= 0x40;            /* wrong old byte */
        p->expected = pc->expected[i];
        p->replacement = pc->replacement[i];
        if (!below(40)) p->expected = 0;
    }
}

static int run_patch(unsigned long iterations)
{
    for (unsigned long i = 0; i < iterations; ++i) {
        struct patch_case pc;
        random_case(&pc);
        targets_reset();
        g_fail_mask = below(3) ? 0 : rng();
        g_libmpr_absent = !below(10);
        if (check_patch("patch", i, &pc)) return 1;
    }
    printf("ok patch cases=%lu\n", iterations);
    return 0;
}

/* Three disjoint patches (appFw, libmpr, appFw across a page edge): every pattern of
 * failures over the first 16 protect calls. */
static int run_patch_exhaustive(void)
{
    struct patch_case pc;
    memset(&pc, 0, sizeof pc);
    pc.count = 3;
    const PilotTarget targets[3] = {PILOT_TARGET_APPFW, PILOT_TARGET_LIBMPR, PILOT_TARGET_APPFW};
    const uint64_t vas[3] = {0x10, 0x20, g_page - 2};
    for (size_t i = 0; i < 3; ++i) {
        PilotPatch *p = &pc.patches[i];
        p->target = targets[i];
        p->elf_va = vas[i];
        p->length = 4;
        for (size_t b = 0; b < 4; ++b) {
            pc.expected[i][b] = stock_byte(targets[i] == PILOT_TARGET_LIBMPR, vas[i] + b);
            pc.replacement[i][b] = (unsigned char)(0xa0 + i * 4 + b);
        }
        p->expected = pc.expected[i];
        p->replacement = pc.replacement[i];
    }
    g_libmpr_absent = 0;
    unsigned long cases = 0;
    for (unsigned long mask = 0; mask < (1ul << 16); ++mask) {
        targets_reset();
        g_fail_mask = mask;
        if (check_patch("patch-exhaustive", mask, &pc)) return 1;
        ++cases;
    }
    printf("ok patch-exhaustive cases=%lu\n", cases);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    g_page = (size_t)sysconf(_SC_PAGESIZE);
    for (int t = 0; t < 2; ++t) {
        g_target[t] = mmap(0, g_page * TARGET_PAGES, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (g_target[t] == MAP_FAILED) return 70;
    }
    g_pilot.optional_features_enabled = 1;
    const char *mode = argv[1];
    if (strcmp(mode, "patch-exhaustive") == 0) return run_patch_exhaustive();
    if (argc < 4) return 2;
    unsigned long iterations = strtoul(argv[2], 0, 10);
    rng_state = strtoull(argv[3], 0, 10) | 1u;
    if (strcmp(mode, "list") == 0) return run_list(iterations);
    if (strcmp(mode, "meta") == 0) return run_meta(iterations, argc - 4, argv + 4);
    if (strcmp(mode, "fuse") == 0) return run_fuse(iterations);
    if (strcmp(mode, "retry") == 0) return run_retry(iterations);
    if (strcmp(mode, "patch") == 0) return run_patch(iterations);
    return 2;
}
