#include "frames.h"
#include <stdio.h>

typedef struct {
    char *directory;
    SDL_RWops *commands;
    Uint64 bytes, limit;
    Uint32 crc, present, first, frames;
    int armed;
} Capture;

/* FNA3D 24.01 has one trace stream per process. All writes are under traceLock. */
static Capture capture;

static void close_capture(void)
{
    if (capture.commands) SDL_RWclose(capture.commands);
    SDL_free(capture.directory);
    SDL_zero(capture);
}

void CR_CancelCapture(void)
{
    if (capture.commands) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION,
            "CelesteRender: capture ended before the requested frames; no manifest written");
    }
    close_capture();
}

static int uint_hint(const char *key, Uint32 *value)
{
    const char *text = SDL_GetHint(key);
    return !text || CR_ParseUint(text, value);
}

int CR_BeginCapture(void)
{
    const char *path = SDL_GetHint("CELESTERENDER_CAPTURE");
    Uint32 mb = 2048;
    if (!path || !*path) return 0;

    /* On Windows the next SDL environment lookup can reuse the same storage. */
    capture.directory = SDL_strdup(path);
    if (!capture.directory) return 0;
    const char *start = SDL_GetHint("CELESTERENDER_START");
    capture.first = 0;
    capture.frames = 1;
    capture.armed = start && SDL_strcmp(start, "trigger") == 0;
    if ((start && !capture.armed && !CR_ParseUint(start, &capture.first)) ||
        !uint_hint("CELESTERENDER_FRAMES", &capture.frames) || !capture.frames ||
        !uint_hint("CELESTERENDER_MAX_MB", &mb) || !mb ||
        capture.first > UINT32_MAX - capture.frames) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: invalid capture range or size limit");
        close_capture();
        return 0;
    }
    capture.limit = (Uint64) mb * 1024 * 1024;
    path = capture.directory;
    if (!CR_MakeDirectory(path) ||
        !(capture.commands = CR_Open(path, "commands.bin", "wb"))) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION,
            "CelesteRender: cannot create %s; use a new directory in an existing parent", path);
        close_capture();
        return 0;
    }
    SDL_Log("CelesteRender: capturing commands to %s%s", path,
        capture.armed ? " (create 'start' inside to begin reference frames)" : "");
    return 1;
}

void CR_WriteCommands(const void *data, Uint32 length)
{
    if (!capture.commands || !length) return;
    if (length > capture.limit - capture.bytes) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: command stream exceeded CELESTERENDER_MAX_MB");
        close_capture();
        return;
    }
    if (SDL_RWwrite(capture.commands, data, 1, length) != length) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: command write failed: %s", SDL_GetError());
        close_capture();
        return;
    }
    capture.crc = SDL_crc32(capture.crc, data, length);
    capture.bytes += length;
}

static int finish_capture(Uint8 endMark)
{
    /* End on a complete Present, not halfway through the next frame. */
    CR_WriteCommands(&endMark, 1);
    if (!capture.commands) return 0;
    int status = SDL_RWclose(capture.commands);
    capture.commands = NULL;
    if (status != 0) return 0;

    char text[192];
    int len = snprintf(text, sizeof(text), CR_MANIFEST, capture.first,
        capture.frames, (unsigned long long) capture.bytes, capture.crc);
    SDL_RWops *file = CR_Open(capture.directory, "manifest.txt", "wb");
    if (!file) return 0;
    int written = SDL_RWwrite(file, text, 1, len) == (size_t) len;
    return SDL_RWclose(file) == 0 && written;
}

/* Return true once the writer must stop, including on I/O errors. */
int CR_CapturePresent(FNA3D_Device *device, Uint8 endMark)
{
    if (!capture.commands) return 1;
    Uint32 frame = capture.present++;
    if (capture.armed) {
        SDL_RWops *trigger = CR_Open(capture.directory, "start", "rb");
        if (!trigger) {
            SDL_ClearError();
            return 0;
        }
        SDL_RWclose(trigger);
        capture.armed = 0;
        capture.first = frame;
    }
    if (frame < capture.first) return 0;

    int w, h;
    Uint8 *pixels = CR_ReadFrame(device, &w, &h);
    int ok = pixels && CR_SaveFrame(capture.directory, "reference", frame, w, h, pixels);
    SDL_free(pixels);
    if (!ok) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: reference %u failed: %s", frame, SDL_GetError());
        close_capture();
        return 1;
    }
    if (frame - capture.first + 1 < capture.frames) return 0;
    if (finish_capture(endMark)) {
        SDL_Log("CelesteRender: captured %u reference frames starting at %u (%llu command bytes)",
            capture.frames, capture.first, (unsigned long long) capture.bytes);
    } else {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: could not finish capture: %s", SDL_GetError());
    }
    close_capture();
    return 1;
}
