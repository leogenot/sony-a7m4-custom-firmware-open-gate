/*
 * Host simulation of the Cine EI card modules (plans/card-loader.md, M5 route B). GPL-3.0-only.
 *
 * Built once per module with -DCINE_EI_SRC='"cine_ei_probe.c"' or '"cine_ei.c"': includes it with CINE_EI_EMU, so the
 * module runs unchanged against fake memory: appFw.so code windows seeded from stock 6.02's bytes, plus the exclusion
 * manager's two .bss arrays (zero, as .bss starts). Commands on stdin, in order:
 *
 *   appfw <va> <hex>      a code window at <va> holding these bytes (load base APPFW_BASE)
 *   ctr <id> <n>          the inhibit counter of param_and_value_id <id> holds <n>
 *   val <param> <hex>     the value-array entry of parameter <param> starts with these bytes
 *   file <name> <text>    the module's own card file <name> holds <text> (\n for newline)
 *   nobase                appFw.so is not loaded
 *   nomgr                 the exclusion_manager instance pointer (CINE_EI_MANAGER) is null
 *   misclear              set_inh_status stops lowering the counter (a clear that does not take)
 *   cascade <from> <to>   a clear of <from> also drops <to>'s counter to 0 (Sony moving another target meanwhile)
 *   init                  pilot_module_init
 *
 * Report, as it happens: "log <line>", "fuse <text>" per fuse write, "w <name> <length> <fnv1a64>" per write_bytes,
 * "p <va>" per memory_patch call, "s mgr=.. src=.. target=.. inhibit=.. -> <counter>" per set_inh_status call. At the
 * end: "d <va> <byte>" per memory byte that differs from its seed, "end".
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CINE_EI_EMU
#include CINE_EI_SRC

#define APPFW_BASE ((uintptr_t)0x5500000000ull)

static struct window { uint32_t va, n; uint8_t *bytes, *seed; } windows[16];
static unsigned window_count;
static int no_base;
static int mis_clear;               /* when set, set_inh_status leaves the counter unchanged (a failed clear) */
static int cascade_from = -1, cascade_to = -1;   /* a clear of cascade_from also zeroes cascade_to's counter */
static struct window *g_counters;   /* the inhibit counter array, so the fake set_inh_status can reach it */

static struct window *window_new(uint32_t va, uint32_t n)
{
    if (window_count == 16) exit(2);
    struct window *w = &windows[window_count++];
    w->va = va;
    w->n = n;
    w->bytes = calloc(n, 1);
    w->seed = calloc(n, 1);
    return w;
}

static uint8_t *appfw_at(uintptr_t address, size_t n)
{
    for (unsigned i = 0; i < window_count; i++) {
        struct window *w = &windows[i];
        if (address >= APPFW_BASE + w->va && address + n <= APPFW_BASE + w->va + w->n)
            return w->bytes + (address - APPFW_BASE - w->va);
    }
    return 0;
}

uintptr_t cine_ei_appfw_base(void) { return no_base ? 0 : APPFW_BASE; }

static PilotStatus memory_read(uintptr_t address, void *output, size_t length)
{
    uint8_t *at = appfw_at(address, length);
    if (!at) return PILOT_STATUS_RANGE;
    memcpy(output, at, length);
    return PILOT_STATUS_OK;
}

static PilotStatus memory_patch(uintptr_t address, const void *expected, const void *replacement, size_t length)
{
    (void)expected, (void)replacement, (void)length;
    printf("p %#lx\n", (unsigned long)(address - APPFW_BASE));
    return PILOT_STATUS_SYSTEM;
}

/* The host stand-in for exclusion_manager::set_inh_status: clear (inhibit==0) lowers the target counter by one and
 * aborts on underflow, as the real cpp:1816 assert does; it records the call as "s ...". base/mgr/src are reported. */
void cine_ei_set_inh_status(uintptr_t base, uintptr_t mgr, uint32_t src, uint32_t target, uint32_t inhibit)
{
    (void)base;
    int32_t c;
    memcpy(&c, g_counters->bytes + 4u * target, 4);
    c += inhibit ? 1 : -1;
    printf("s mgr=%#lx src=%u target=%u inhibit=%u -> %d\n", (unsigned long)mgr, src, target, inhibit, c);
    if (c < 0) { printf("UNDERFLOW target=%u\n", target); exit(3); }
    if (!mis_clear) memcpy(g_counters->bytes + 4u * target, &c, 4);
    if (!inhibit && (int)target == cascade_from) memset(g_counters->bytes + 4u * (unsigned)cascade_to, 0, 4);
}

static struct card_file { char name[32]; char text[64]; int used; } files[8];

static struct card_file *card_file(const char *name, int create)
{
    for (unsigned i = 0; i < 8; i++)
        if (files[i].used && !strcmp(files[i].name, name)) return &files[i];
    for (unsigned i = 0; create && i < 8; i++)
        if (!files[i].used) {
            files[i].used = 1;
            snprintf(files[i].name, sizeof files[i].name, "%s", name);
            return &files[i];
        }
    return 0;
}

static PilotStatus file_read(const PilotFileApi *file, const char *name, char *buffer, size_t capacity)
{
    (void)file;
    struct card_file *f = card_file(name, 0);
    if (!f) return PILOT_STATUS_NOT_FOUND;
    if (strlen(f->text) >= capacity) return PILOT_STATUS_RANGE;
    memcpy(buffer, f->text, strlen(f->text) + 1);
    return PILOT_STATUS_OK;
}

static PilotStatus file_write(const PilotFileApi *file, const char *name, const char *text)
{
    (void)file;
    struct card_file *f = card_file(name, 1);
    if (!f || strlen(text) >= sizeof f->text) return PILOT_STATUS_INVALID_ARGUMENT;
    snprintf(f->text, sizeof f->text, "%s", text);
    printf("%s %.*s\n", name, (int)strcspn(text, "\n"), text);
    return PILOT_STATUS_OK;
}

static PilotStatus file_write_bytes(const PilotFileApi *file, const char *name, const void *data, size_t length)
{
    (void)file;
    uint64_t hash = 0xcbf29ce484222325ull;
    for (size_t i = 0; i < length; i++) hash = (hash ^ ((const uint8_t *)data)[i]) * 0x100000001b3ull;
    printf("w %s %zu %016llx\n", name, length, (unsigned long long)hash);
    return PILOT_STATUS_OK;
}

static PilotStatus log_print(const PilotModuleLogApi *log, const char *message)
{
    (void)log;
    printf("log %s\n", message);
    return PILOT_STATUS_OK;
}

static const PilotFileApi file_api = {sizeof file_api, 0, file_read, file_write, 0, 0, file_write_bytes, 0};
static const PilotModuleLogApi mlog_api = {0, log_print};

static size_t hex_into(uint8_t *dst, size_t capacity, const char *hex)
{
    size_t n = 0;
    for (unsigned v; n < capacity && sscanf(hex, "%2x", &v) == 1; hex += 2) dst[n++] = (uint8_t)v;
    return n;
}

int main(void)
{
    setvbuf(stdout, 0, _IOLBF, 0);
    PilotApi api = {PILOT_ABI_VERSION, sizeof api, 0, 0, 0, memory_read, memory_patch, 0, &file_api, 0, &mlog_api, 0,
                    "emu"};
    struct window *counters = window_new(CINE_EI_COUNTERS, CINE_EI_COUNTER_COUNT * 4u);
    struct window *values = window_new(CINE_EI_VALUES, CINE_EI_PARAM_COUNT * CINE_EI_VALUE_STRIDE);
    struct window *manager = window_new(CINE_EI_MANAGER, 8u);   /* the exclusion_manager instance pointer slot */
    g_counters = counters;
    uint64_t mgr_ptr = 0xC0FFEE00ull;                          /* a non-null live instance, as after boot */
    memcpy(manager->bytes, &mgr_ptr, 8);
    memcpy(manager->seed, &mgr_ptr, 8);
    static char line[8192], word[16], arg[8000], hex[8000];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        arg[0] = 0;
        if (sscanf(line, "%15s %7999[^\n]", word, arg) < 1) continue;
        unsigned at, n;
        if (!strcmp(word, "appfw")) {
            if (sscanf(arg, "%x %7999s", &at, hex) != 2) return 2;
            struct window *w = window_new(at, (uint32_t)(strlen(hex) / 2));
            hex_into(w->bytes, w->n, hex);
            memcpy(w->seed, w->bytes, w->n);
        } else if (!strcmp(word, "ctr")) {
            if (sscanf(arg, "%u %u", &at, &n) != 2 || at >= CINE_EI_COUNTER_COUNT) return 2;
            memcpy(counters->bytes + 4u * at, &n, 4);
            memcpy(counters->seed + 4u * at, &n, 4);
        } else if (!strcmp(word, "val")) {
            if (sscanf(arg, "%x %7999s", &at, hex) != 2 || at >= CINE_EI_PARAM_COUNT) return 2;
            size_t k = hex_into(values->bytes + at * CINE_EI_VALUE_STRIDE, CINE_EI_VALUE_STRIDE, hex);
            memcpy(values->seed + at * CINE_EI_VALUE_STRIDE, values->bytes + at * CINE_EI_VALUE_STRIDE, k);
        } else if (!strcmp(word, "file")) {
            char name[32];
            int skip = 0;
            if (sscanf(arg, "%31s%n", name, &skip) < 1) return 2;
            struct card_file *f = card_file(name, 1);
            if (!f) return 2;
            const char *text = arg[skip] ? arg + skip + 1 : "";
            size_t k = 0;
            for (const char *c = text; *c && k + 1 < sizeof f->text; c++)
                f->text[k++] = c[0] == '\\' && c[1] == 'n' ? (c++, '\n') : *c;
            f->text[k] = 0;
        } else if (!strcmp(word, "nobase")) {
            no_base = 1;
        } else if (!strcmp(word, "nomgr")) {
            memset(manager->bytes, 0, 8);          /* the exclusion_manager instance is not live */
            memset(manager->seed, 0, 8);
        } else if (!strcmp(word, "misclear")) {
            mis_clear = 1;                         /* set_inh_status no longer lowers the counter */
        } else if (!strcmp(word, "cascade")) {
            if (sscanf(arg, "%u %u", &at, &n) != 2 || at >= CINE_EI_COUNTER_COUNT || n >= CINE_EI_COUNTER_COUNT) return 2;
            cascade_from = (int)at, cascade_to = (int)n;
        } else if (!strcmp(word, "init")) {
            printf("init %d\n", (int)pilot_module_init(&api));
        }
    }
    for (unsigned i = 0; i < window_count; i++)
        for (uint32_t j = 0; j < windows[i].n; j++)
            if (windows[i].bytes[j] != windows[i].seed[j]) printf("d %#x %02x\n", windows[i].va + j, windows[i].bytes[j]);
    printf("end\n");
    return 0;
}
