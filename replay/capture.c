#include "passes.h"
#include "gpu.h"
#include <stdio.h>

typedef struct {
    char *directory;
    SDL_RWops *commands, *outputs, *index;
    Uint64 bytes, passBytes, limit;
    Uint32 crc, passCrc, attachments, present, first, frames, gpuOps;
    int armed;
} Capture;

/* FNA3D 24.01 has one trace stream per process. All writes are under traceLock. */
static Capture capture;
CR_Passes *CR_recording;

void CR_CaptureGpuOp(void)
{
    capture.gpuOps++;
}

static void close_capture(void)
{
    if (capture.commands) SDL_RWclose(capture.commands);
    if (capture.outputs) SDL_RWclose(capture.outputs);
    if (capture.index) SDL_RWclose(capture.index);
    CR_FreePasses(CR_recording);
    CR_recording = NULL;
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

static int save_attachment(void *user, FNA3D_Device *device, FNA3D_Texture *texture,
    const CR_Attachment *info, int length)
{
    Capture *c = user;
    Uint64 size = sizeof(*info) + (Uint64) length;
    /* command includes bytes that are still buffered in the FNA tracer. */
    if (size > c->limit - c->passBytes || info->command > c->limit - c->passBytes - size) {
        SDL_SetError("Capture exceeded CELESTERENDER_MAX_MB including pass data");
        return 0;
    }
    Uint8 *pixels = CR_ReadAttachment(device, texture, info, length);
    if (!pixels) return 0;
    int ok = SDL_RWwrite(c->outputs, info, sizeof(*info), 1) == 1 &&
        SDL_RWwrite(c->outputs, pixels, 1, length) == (size_t) length &&
        CR_WriteIdentity(c->index, c->first, info, c->passBytes + sizeof(*info), length) &&
        SDL_RWwrite(c->index, "\n", 1, 1) == 1;
    if (ok) {
        c->passCrc = SDL_crc32(c->passCrc, info, sizeof(*info));
        c->passCrc = SDL_crc32(c->passCrc, pixels, length);
        c->passBytes += size;
        c->attachments++;
    }
    SDL_free(pixels);
    return ok;
}

void CR_CaptureBoundary(FNA3D_Device *device, Uint32 pending, CR_Boundary boundary, const char *marker)
{
    if (!CR_EndPass(CR_recording, device, capture.bytes + pending, boundary, marker)) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: pass capture aborted: %s", SDL_GetError());
        close_capture();
    }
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
    if (SDL_GetHintBoolean("CELESTERENDER_PASSES", SDL_FALSE)) {
        static const char header[] = CR_CSV_FIELDS "\n";
        CR_recording = CR_NewPasses(capture.armed ? UINT32_MAX : capture.first, save_attachment, &capture);
        capture.outputs = CR_Open(path, "passes.bin", "wb");
        capture.index = CR_Open(path, "passes.csv", "wb");
        if (!CR_recording || !capture.outputs || !capture.index ||
            SDL_RWwrite(capture.index, header, 1, sizeof(header) - 1) != sizeof(header) - 1) {
            SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: cannot initialize pass capture");
            close_capture();
            return 0;
        }
    }
    SDL_Log("CelesteRender: capturing commands to %s%s", path,
        capture.armed ? " (create 'start' inside to begin reference frames)" : "");
    return 1;
}

void CR_WriteCommands(const void *data, Uint32 length)
{
    if (!capture.commands || !length) return;
    if (length > capture.limit - capture.bytes - capture.passBytes) {
        SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "CelesteRender: streams exceeded CELESTERENDER_MAX_MB");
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

    char text[256];
    int len;
    if (CR_recording) {
        int outputs = SDL_RWclose(capture.outputs);
        int index = SDL_RWclose(capture.index);
        capture.outputs = capture.index = NULL;
        if (!capture.attachments || outputs || index) {
            SDL_SetError("Missing or unfinished attachment data");
            return 0;
        }
    }
    if (capture.gpuOps) {
        len = snprintf(text, sizeof(text), CR_MANIFEST_V3, capture.first, capture.frames,
            (unsigned long long) capture.bytes, capture.crc, capture.attachments,
            (unsigned long long) capture.passBytes, capture.passCrc, capture.gpuOps);
    } else if (CR_recording) {
        len = snprintf(text, sizeof(text), CR_MANIFEST_V2, capture.first, capture.frames,
            (unsigned long long) capture.bytes, capture.crc, capture.attachments,
            (unsigned long long) capture.passBytes, capture.passCrc);
    } else {
        len = snprintf(text, sizeof(text), CR_MANIFEST, capture.first,
            capture.frames, (unsigned long long) capture.bytes, capture.crc);
    }
    if (len <= 0 || (size_t) len >= sizeof(text)) return 0;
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
        if (CR_recording) {
            /* We observed the trigger at the end of this frame. Its earlier
             * passes have already gone by, so select the next complete one. */
            if (frame >= UINT32_MAX - capture.frames) {
                close_capture();
                return 1;
            }
            capture.first = frame + 1;
            CR_ArmPasses(CR_recording, capture.first);
            return 0;
        }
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
