#include "frames.h"
#include "FNA3D_Image.h"

#ifdef CR_CAPTURE_LIBRARY
#include "FNA3D_Driver.h"
#endif

#include <limits.h>
#ifdef _WIN32
#include <direct.h>
#else
#include <sys/stat.h>
#endif

int CR_ParseUint(const char *text, Uint32 *value)
{
    Uint32 n = 0;
    if (!text || !*text) return 0;
    for (; *text; ++text) {
        unsigned digit = (unsigned) (*text - '0');
        if (digit > 9 || n > (UINT32_MAX - digit) / 10) return 0;
        n = n * 10 + digit;
    }
    *value = n;
    return 1;
}

/* A trace/report owns a new directory. Never mix runs or overwrite references. */
int CR_MakeDirectory(const char *path)
{
#ifdef _WIN32
    wchar_t *wide = (wchar_t *) SDL_iconv_string("UTF-16LE", "UTF-8", path, SDL_strlen(path) + 1);
    int ok = wide && _wmkdir(wide) == 0;
    SDL_free(wide);
    return ok;
#else
    return mkdir(path, 0700) == 0;
#endif
}

SDL_RWops *CR_Open(const char *directory, const char *name, const char *mode)
{
    char *path = NULL;
    if (SDL_asprintf(&path, "%s/%s", directory, name) < 0) return NULL;
    SDL_RWops *file = SDL_RWFromFile(path, mode);
    SDL_free(path);
    return file;
}

SDL_RWops *CR_OpenFrame(const char *directory, const char *kind, Uint32 frame, const char *mode)
{
    char name[64];
    SDL_snprintf(name, sizeof(name), "%s-%08u.png", kind, frame);
    return CR_Open(directory, name, mode);
}

Uint8 *CR_ReadFrame(FNA3D_Device *device, int *w, int *h)
{
    FNA3D_GetBackbufferSize(device, w, h);
    if (*w <= 0 || *h <= 0 || *w > INT_MAX / 4 / *h ||
        FNA3D_GetBackbufferSurfaceFormat(device) != FNA3D_SURFACEFORMAT_COLOR) {
        SDL_SetError("Expected a Color (RGBA8) backbuffer, got %dx%d format %d",
            *w, *h, (int) FNA3D_GetBackbufferSurfaceFormat(device));
        return NULL;
    }

    int bytes = *w * *h * 4;
    Uint8 *pixels = SDL_malloc(bytes);
    if (!pixels) {
        SDL_OutOfMemory();
        return NULL;
    }
#ifdef CR_CAPTURE_LIBRARY
    /* A diagnostic readback must not itself become a recorded command. */
    device->ReadBackbuffer(device->driverData, 0, 0, *w, *h, pixels, bytes);
#else
    FNA3D_ReadBackbuffer(device, 0, 0, *w, *h, pixels, bytes);
#endif
    /* Compare visible RGB only. Backbuffer alpha is not presented. */
    for (int i = 3; i < bytes; i += 4) pixels[i] = 255;
    return pixels;
}

typedef struct {
    SDL_RWops *file;
    int wrote, failed;
} PngSink;

static void write_png(void *ctx, void *data, int size)
{
    PngSink *sink = ctx;
    if (size <= 0 || SDL_RWwrite(sink->file, data, 1, size) != (size_t) size) sink->failed = 1;
    sink->wrote = 1;
}

int CR_SaveFrame(const char *directory, const char *kind, Uint32 frame, int w, int h, Uint8 *pixels)
{
    PngSink sink = { CR_OpenFrame(directory, kind, frame, "wb"), 0, 0 };
    if (!sink.file) return 0;
    FNA3D_Image_SavePNG(write_png, &sink, w, h, w, h, pixels);
    return SDL_RWclose(sink.file) == 0 && sink.wrote && !sink.failed;
}
