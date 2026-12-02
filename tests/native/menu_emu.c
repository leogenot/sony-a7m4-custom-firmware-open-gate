/*
 * Host simulation of the menu card module (plans/card-loader.md, M3). GPL-3.0-only.
 *
 * Includes native/card-loader/modules/menu/menu.c with MENU_EMU, so the module runs unchanged against fake memory:
 * appFw.so windows seeded from stock 6.02's bytes (relocated pointers included), a libObj.so image seeded with stock
 * 6.02's guard words and a fake text maker in its place, a fake Fsys holding the card's files, and the menu calling
 * whatever getter, setter and commit the leaf points at. Commands on stdin, in order:
 *
 *   appfw <va> <hex>      an appFw.so window at <va> holding these bytes (load base APPFW_BASE)
 *   lobj <va> <hex>       libObj.so bytes at <va>
 *   nosym                 sys_getInstance is not exported
 *   instance <n>          the ResourceManager is up from the n-th "get" on (default 1; 0: never)
 *   maketext fail         the text maker returns -1
 *   file <path> <text>    a card file at start (\n and \r for newline and carriage return)
 *   fuse <text>           the module's own fuse holds <text> at start
 *   failpatch <n>         the n-th memory_patch call returns PILOT_STATUS_SYSTEM
 *   init                  pilot_module_init
 *   get | set <raw> | commit <alias>   call the leaf's getter, setter or commit (skipped while it is Sony's)
 *
 * Report, as it happens: "log <line>", "fuse <state>", "p <va> <old hex> <new>" per memory_patch that wrote (new is
 * hex, or getter/setter/commit for menu.so's functions), "t <id> <label>" per text made, "got <value>", "stock <what>".
 * At the end: "d <va> <byte>" per appFw byte that differs from the seed, "file <path> <hex>" per card file, "end".
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int fake_open(const char *path, void **handle, int flags);
static int fake_read(void *handle, void *buffer, size_t length);
static int fake_write(void *handle, const void *buffer, size_t length);
static int fake_flush(void *handle);
static int fake_close(void *handle);
static int fake_error(void) { return 0; }

#define MENU_EMU
#include "menu.c"

#define APPFW_BASE ((uintptr_t)0x5500000000ull)
#define LIBOBJ_BYTES 0x2d2000u

static struct window { uint32_t va, n; uint8_t *bytes, *seed; } windows[8];
static unsigned window_count;
static uint8_t *libobj;
static int no_symbol, make_text_fails;
static unsigned instance_from = 1, instance_reads, text_count, patch_calls, fail_patch;
static uint8_t fake_instance[0x40], fake_obj[0x10];

static uint8_t *appfw_at(uintptr_t address, size_t n)
{
    for (unsigned i = 0; i < window_count; i++) {
        struct window *w = &windows[i];
        if (address >= APPFW_BASE + w->va && address + n <= APPFW_BASE + w->va + w->n)
            return w->bytes + (address - APPFW_BASE - w->va);
    }
    return 0;
}

uintptr_t menu_appfw_base(void) { return APPFW_BASE; }

void *menu_resolve(const char *name)
{
    if (!strcmp(name, MENU_GET_INSTANCE)) return no_symbol ? 0 : libobj + MENU_GET_INSTANCE_VA;
    if (!strcmp(name, "Fsys_Open")) return (void *)fake_open;
    if (!strcmp(name, "Fsys_Read")) return (void *)fake_read;
    if (!strcmp(name, "Fsys_Write")) return (void *)fake_write;
    if (!strcmp(name, "Fsys_Flush")) return (void *)fake_flush;
    if (!strcmp(name, "Fsys_Close")) return (void *)fake_close;
    if (!strcmp(name, "pf2_errnum") || !strcmp(name, "pf2_inerrnum")) return (void *)fake_error;
    return 0;
}

uintptr_t menu_libobj_offset(const void *at)
{
    const uint8_t *p = at;
    return p >= libobj && p < libobj + LIBOBJ_BYTES ? (uintptr_t)(p - libobj) : UINTPTR_MAX;
}

/* The instance pointer the module reads before making texts: non-null from the instance_from-th "get" on. */
static void instance_tick(void)
{
    instance_reads++;
    uintptr_t value = instance_from && instance_reads >= instance_from ? (uintptr_t)fake_instance : 0;
    memcpy(libobj + MENU_GET_INSTANCE_VA + MENU_INSTANCE_DELTA, &value, sizeof value);
}

uint32_t menu_call_make_text(uintptr_t at, void *obj, const char *label, void *out)
{
    if (at != (uintptr_t)(libobj + MENU_GET_INSTANCE_VA - MENU_MAKE_TEXT_DELTA) || obj != fake_obj) {
        printf("FAIL text maker called at %#lx with obj %p\n", (unsigned long)at, obj);
        exit(1);
    }
    if (make_text_fails) return 0xffffffffu;
    uint32_t id = 0x01000100u + ++text_count;
    memset(out, 0xab, 16);              /* the holder must be 16 writable bytes */
    printf("t %#x %s\n", id, label);
    return id;
}

static PilotStatus memory_read(uintptr_t address, void *output, size_t length)
{
    uint8_t *at = appfw_at(address, length);
    if (!at) return PILOT_STATUS_RANGE;
    memcpy(output, at, length);
    return PILOT_STATUS_OK;
}

static void print_value(const uint8_t *bytes, size_t n)
{
    uint64_t value = 0;
    if (n == 8) memcpy(&value, bytes, 8);
    if (n == 8 && value == (uintptr_t)menu_getter) printf("getter");
    else if (n == 8 && value == (uintptr_t)menu_setter) printf("setter");
    else if (n == 8 && value == (uintptr_t)menu_commit) printf("commit");
    else for (size_t i = 0; i < n; i++) printf("%02x", bytes[i]);
}

static PilotStatus memory_patch(uintptr_t address, const void *expected, const void *replacement, size_t length)
{
    if (++patch_calls == fail_patch) return PILOT_STATUS_SYSTEM;
    uint8_t *at = appfw_at(address, length);
    if (!at || length > 64) return PILOT_STATUS_RANGE;
    if (memcmp(at, expected, length)) return PILOT_STATUS_CONFLICT;
    printf("p %#lx ", (unsigned long)(address - APPFW_BASE));
    print_value(expected, length);
    printf(" ");
    print_value(replacement, length);
    printf("\n");
    memcpy(at, replacement, length);
    return PILOT_STATUS_OK;
}

static PilotStatus get_module_dir(const char *name, char *buffer, size_t capacity)
{
    return snprintf(buffer, capacity, "X:/pilot/modules/%s/", name) < (int)capacity ? PILOT_STATUS_OK : PILOT_STATUS_RANGE;
}

/* The card: a few files by path. */
static struct card_file { char path[192]; char text[64]; size_t n; int used; } files[8];
static struct handle { struct card_file *file; size_t at; int writing; } handles[4];

static struct card_file *find_file(const char *path, int create)
{
    for (unsigned i = 0; i < 8; i++)
        if (files[i].used && !strcmp(files[i].path, path)) return &files[i];
    if (!create) return 0;
    for (unsigned i = 0; i < 8; i++)
        if (!files[i].used) {
            files[i].used = 1;
            snprintf(files[i].path, sizeof files[i].path, "%s", path);
            return &files[i];
        }
    return 0;
}

static int fake_open(const char *path, void **handle, int flags)
{
    struct card_file *file = find_file(path, flags == FSYS_OPEN_CREATE);
    if (!file) return (int)0x80000051u;
    for (unsigned i = 0; i < 4; i++)
        if (!handles[i].file) {
            handles[i] = (struct handle){file, 0, flags != FSYS_OPEN_READ};
            /* Create is not assumed to truncate: the old bytes stay past what is written (worst case). */
            *handle = &handles[i];
            return 0;
        }
    return -1;
}

static int fake_read(void *handle, void *buffer, size_t length)
{
    struct handle *h = handle;
    size_t left = h->file->n - h->at, k = left < length ? left : length;
    memcpy(buffer, h->file->text + h->at, k);
    h->at += k;
    return (int)k;
}

static int fake_write(void *handle, const void *buffer, size_t length)
{
    struct handle *h = handle;
    if (!h->writing || h->at + length > sizeof h->file->text) return -1;
    memcpy(h->file->text + h->at, buffer, length);
    h->at += length;
    if (h->at > h->file->n) h->file->n = h->at;
    return (int)length;
}

static int fake_flush(void *handle) { (void)handle; return 0; }
static int fake_close(void *handle) { ((struct handle *)handle)->file = 0; return 0; }

static char fuse_text[64];
static int has_fuse;

static PilotStatus file_read(const PilotFileApi *file, const char *name, char *buffer, size_t capacity)
{
    (void)file;
    if (strcmp(name, "fuse") || !has_fuse) return PILOT_STATUS_NOT_FOUND;
    if (strlen(fuse_text) >= capacity) return PILOT_STATUS_RANGE;
    memcpy(buffer, fuse_text, strlen(fuse_text) + 1);
    return PILOT_STATUS_OK;
}

static PilotStatus file_write(const PilotFileApi *file, const char *name, const char *text)
{
    (void)file;
    if (strcmp(name, "fuse") || strlen(text) >= sizeof fuse_text) return PILOT_STATUS_INVALID_ARGUMENT;
    snprintf(fuse_text, sizeof fuse_text, "%s", text);
    has_fuse = 1;
    printf("fuse %.*s\n", (int)strcspn(text, "\n"), text);
    return PILOT_STATUS_OK;
}

static PilotStatus log_print(const PilotModuleLogApi *log, const char *message)
{
    (void)log;
    printf("log %s\n", message);
    return PILOT_STATUS_OK;
}

static const PilotFileApi file_api = {sizeof file_api, 0, file_read, file_write, 0, 0, 0, 0};
static const PilotModuleLogApi mlog_api = {0, log_print};

static size_t hex_into(uint8_t *dst, size_t capacity, const char *hex)
{
    size_t n = 0;
    for (unsigned v; n < capacity && sscanf(hex, "%2x", &v) == 1; hex += 2) dst[n++] = (uint8_t)v;
    return n;
}

/* The leaf's callback at +field, or 0 while it is still Sony's (not one of menu.so's functions). */
static uintptr_t leaf_callback(uint32_t field)
{
    uint64_t value;
    if (memory_read(APPFW_BASE + 0x5913fb8u + field, &value, sizeof value) != PILOT_STATUS_OK) {
        printf("FAIL no leaf window\n");
        exit(1);
    }
    return value == (uintptr_t)menu_getter || value == (uintptr_t)menu_setter || value == (uintptr_t)menu_commit
         ? (uintptr_t)value : 0;
}

int main(void)
{
    setvbuf(stdout, 0, _IOLBF, 0);
    libobj = calloc(1, LIBOBJ_BYTES);
    memcpy(fake_instance + MENU_INSTANCE_OBJ, &(void *){fake_obj}, sizeof(void *));
    PilotApi api = {PILOT_ABI_VERSION, sizeof api, 0, 0, 0, memory_read, memory_patch, get_module_dir, &file_api, 0,
                    &mlog_api, 0, "emu"};
    static char line[16384], word[16], arg[16000];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        arg[0] = 0;
        if (sscanf(line, "%15s %15999[^\n]", word, arg) < 1) continue;
        if (!strcmp(word, "appfw") && window_count < 8) {
            unsigned va;
            static char hex[16000];
            if (sscanf(arg, "%x %15999s", &va, hex) != 2) return 2;
            struct window *w = &windows[window_count++];
            w->va = va;
            w->bytes = malloc(strlen(hex) / 2);
            w->n = (uint32_t)hex_into(w->bytes, strlen(hex) / 2, hex);
            w->seed = malloc(w->n);
            memcpy(w->seed, w->bytes, w->n);
        } else if (!strcmp(word, "lobj")) {
            unsigned va;
            char hex[256];
            if (sscanf(arg, "%x %255s", &va, hex) != 2 || va + strlen(hex) / 2 > LIBOBJ_BYTES) return 2;
            hex_into(libobj + va, strlen(hex) / 2, hex);
        } else if (!strcmp(word, "nosym")) {
            no_symbol = 1;
        } else if (!strcmp(word, "instance")) {
            instance_from = (unsigned)strtoul(arg, 0, 10);
        } else if (!strcmp(word, "maketext")) {
            make_text_fails = !strcmp(arg, "fail");
        } else if (!strcmp(word, "file")) {
            char path[192], text[64] = {0};
            if (sscanf(arg, "%191s %63[^\n]", path, text) < 1) return 2;
            struct card_file *f = find_file(path, 1);
            size_t n = 0;
            for (const char *c = text; *c && n < sizeof f->text; c++)
                f->text[n++] = c[0] != '\\' ? *c : c[1] == 'n' ? (c++, '\n') : c[1] == 'r' ? (c++, '\r') : *c;
            f->n = n;
        } else if (!strcmp(word, "fuse")) {
            has_fuse = 1;
            snprintf(fuse_text, sizeof fuse_text, "%s\n", arg);
        } else if (!strcmp(word, "failpatch")) {
            fail_patch = (unsigned)strtoul(arg, 0, 10);
        } else if (!strcmp(word, "init")) {
            printf("init %d\n", (int)pilot_module_init(&api));
        } else if (!strcmp(word, "get")) {
            uintptr_t at = leaf_callback(0x78);
            instance_tick();
            if (at) printf("got %u\n", ((uint32_t(*)(void))at)());
            else printf("stock getter\n");
        } else if (!strcmp(word, "set")) {
            uintptr_t at = leaf_callback(0x80);
            if (at) ((void (*)(uint32_t))at)((uint32_t)strtoul(arg, 0, 10));
            else printf("stock setter\n");
        } else if (!strcmp(word, "commit")) {
            uintptr_t at = leaf_callback(0x88);
            if (at) printf("committed %u\n", ((uint32_t(*)(uint32_t))at)((uint32_t)strtoul(arg, 0, 10)));
            else printf("stock commit\n");
        }
    }
    for (unsigned i = 0; i < window_count; i++)
        for (uint32_t j = 0; j < windows[i].n; j++)
            if (windows[i].bytes[j] != windows[i].seed[j]) printf("d %#x %02x\n", windows[i].va + j, windows[i].bytes[j]);
    for (unsigned i = 0; i < 8; i++) {
        if (!files[i].used) continue;
        printf("file %s ", files[i].path);
        for (size_t j = 0; j < files[i].n; j++) printf("%02x", (uint8_t)files[i].text[j]);
        printf("\n");
    }
    printf("end\n");
    return 0;
}
