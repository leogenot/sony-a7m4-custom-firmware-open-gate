/*
 * Host simulation of the DCI card module (plans/card-loader.md, M4). GPL-3.0-only.
 *
 * Includes native/card-loader/modules/dci/dci.c with DCI_EMU, so the module runs unchanged against fake memory:
 * appFw.so windows seeded from stock 6.02's bytes and a fake Fsys holding the card's files. Commands on stdin, in order:
 *
 *   appfw <va> <hex>      an appFw.so window at <va> holding these bytes (load base APPFW_BASE)
 *   nosym <name>          <name> is not exported
 *   file <path> <text>    a card file at start (\n and \r for newline and carriage return)
 *   fuse <text>           the module's own fuse holds <text> at start
 *   failpatch <n>         the n-th memory_patch call returns PILOT_STATUS_SYSTEM
 *   init                  pilot_module_init
 *
 * Report, as it happens: "log <line>", "fuse <state>", "p <va> <old hex> <new hex>" per memory_patch that wrote. At the
 * end: "d <va> <byte>" per appFw byte that differs from the seed, "end".
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int fake_open(const char *path, void **handle, int flags);
static int fake_read(void *handle, void *buffer, size_t length);
static int fake_close(void *handle);
static int fake_error(void) { return 0; }

#define DCI_EMU
#include "dci.c"

#define APPFW_BASE ((uintptr_t)0x5500000000ull)

static struct window { uint32_t va, n; uint8_t *bytes, *seed; } windows[8];
static unsigned window_count, patch_calls, fail_patch;
static char missing[32];

static uint8_t *appfw_at(uintptr_t address, size_t n)
{
    for (unsigned i = 0; i < window_count; i++) {
        struct window *w = &windows[i];
        if (address >= APPFW_BASE + w->va && address + n <= APPFW_BASE + w->va + w->n)
            return w->bytes + (address - APPFW_BASE - w->va);
    }
    return 0;
}

uintptr_t dci_appfw_base(void) { return APPFW_BASE; }

void *dci_resolve(const char *name)
{
    if (!strcmp(name, missing)) return 0;
    if (!strcmp(name, "Fsys_Open")) return (void *)fake_open;
    if (!strcmp(name, "Fsys_Read")) return (void *)fake_read;
    if (!strcmp(name, "Fsys_Close")) return (void *)fake_close;
    if (!strcmp(name, "pf2_errnum") || !strcmp(name, "pf2_inerrnum")) return (void *)fake_error;
    return 0;
}

static PilotStatus memory_read(uintptr_t address, void *output, size_t length)
{
    uint8_t *at = appfw_at(address, length);
    if (!at) return PILOT_STATUS_RANGE;
    memcpy(output, at, length);
    return PILOT_STATUS_OK;
}

static PilotStatus memory_patch(uintptr_t address, const void *expected, const void *replacement, size_t length)
{
    if (++patch_calls == fail_patch) return PILOT_STATUS_SYSTEM;
    uint8_t *at = appfw_at(address, length);
    if (!at || length > 64) return PILOT_STATUS_RANGE;
    if (memcmp(at, expected, length)) return PILOT_STATUS_CONFLICT;
    printf("p %#lx ", (unsigned long)(address - APPFW_BASE));
    for (size_t i = 0; i < length; i++) printf("%02x", ((const uint8_t *)expected)[i]);
    printf(" ");
    for (size_t i = 0; i < length; i++) printf("%02x", ((const uint8_t *)replacement)[i]);
    printf("\n");
    memcpy(at, replacement, length);
    return PILOT_STATUS_OK;
}

static PilotStatus get_module_dir(const char *name, char *buffer, size_t capacity)
{
    return snprintf(buffer, capacity, "X:/pilot/modules/%s/", name) < (int)capacity ? PILOT_STATUS_OK : PILOT_STATUS_RANGE;
}

/* The card: a few files by path, read-only for the module. */
static struct card_file { char path[192]; char text[64]; size_t n; int used; } files[8];
static struct handle { struct card_file *file; size_t at; } handles[4];

static int fake_open(const char *path, void **handle, int flags)
{
    if (flags != FSYS_OPEN_READ) {
        printf("FAIL Fsys_Open with flags %d: the module only reads\n", flags);
        exit(1);
    }
    for (unsigned i = 0; i < 8; i++)
        if (files[i].used && !strcmp(files[i].path, path))
            for (unsigned j = 0; j < 4; j++)
                if (!handles[j].file) {
                    handles[j] = (struct handle){&files[i], 0};
                    *handle = &handles[j];
                    return 0;
                }
    return (int)0x80000051u;
}

static int fake_read(void *handle, void *buffer, size_t length)
{
    struct handle *h = handle;
    size_t left = h->file->n - h->at, k = left < length ? left : length;
    memcpy(buffer, h->file->text + h->at, k);
    h->at += k;
    return (int)k;
}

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

int main(void)
{
    setvbuf(stdout, 0, _IOLBF, 0);
    PilotApi api = {PILOT_ABI_VERSION, sizeof api, 0, 0, 0, memory_read, memory_patch, get_module_dir, &file_api, 0,
                    &mlog_api, 0, "emu"};
    static char line[8192], word[16], arg[8000];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        arg[0] = 0;
        if (sscanf(line, "%15s %7999[^\n]", word, arg) < 1) continue;
        if (!strcmp(word, "appfw") && window_count < 8) {
            unsigned va;
            static char hex[8000];
            if (sscanf(arg, "%x %7999s", &va, hex) != 2) return 2;
            struct window *w = &windows[window_count++];
            w->va = va;
            w->bytes = malloc(strlen(hex) / 2);
            w->n = (uint32_t)hex_into(w->bytes, strlen(hex) / 2, hex);
            w->seed = malloc(w->n);
            memcpy(w->seed, w->bytes, w->n);
        } else if (!strcmp(word, "nosym")) {
            snprintf(missing, sizeof missing, "%s", arg);
        } else if (!strcmp(word, "file")) {
            char path[192], text[64] = {0};
            int at = 0;   /* keep the text's own leading blanks: only the one space after the path is a separator */
            if (sscanf(arg, "%191s%n", path, &at) < 1) return 2;
            snprintf(text, sizeof text, "%s", arg[at] ? arg + at + 1 : "");
            struct card_file *f = 0;
            for (unsigned i = 0; i < 8 && !f; i++)
                if (!files[i].used) f = &files[i];
            if (!f) return 2;
            f->used = 1;
            snprintf(f->path, sizeof f->path, "%s", path);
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
        }
    }
    for (unsigned i = 0; i < window_count; i++)
        for (uint32_t j = 0; j < windows[i].n; j++)
            if (windows[i].bytes[j] != windows[i].seed[j]) printf("d %#x %02x\n", windows[i].va + j, windows[i].bytes[j]);
    printf("end\n");
    return 0;
}
