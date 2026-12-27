#include "passes.h"

#ifdef CR_CAPTURE_LIBRARY
#include "FNA3D_Driver.h"
#endif

#include <limits.h>
#include <stdio.h>

typedef struct {
    FNA3D_Texture *texture;
    Uint32 id;
    FNA3D_SurfaceFormat format;
    int width, height;
} Target;

struct CR_Passes {
    CR_Observe observe;
    void *user;
    Target *live;
    int count, capacity;
    Uint32 lastId, first, present, ordinal, draws, clears, computeMask;
    FNA3D_RenderTargetBinding bound[4]; /* FNA3D 24.01 MAX_RENDERTARGET_BINDINGS */
    int boundCount, failed;
    char technique[64], lastDraw[64], label[64];
};

CR_Passes *CR_NewPasses(Uint32 first, CR_Observe observe, void *user)
{
    CR_Passes *s = SDL_calloc(1, sizeof(*s));
    if (!s) return NULL;
    s->first = first;
    s->observe = observe;
    s->user = user;
    return s;
}

void CR_FreePasses(CR_Passes *s)
{
    if (!s) return;
    SDL_free(s->live);
    SDL_free(s);
}

void CR_ArmPasses(CR_Passes *s, Uint32 first)
{
    s->first = first;
}

void CR_RegisterTarget(CR_Passes *s, FNA3D_Texture *texture, FNA3D_SurfaceFormat format, int w, int h)
{
    if (!s || s->failed) return;
    if (s->capacity == s->count) {
        int capacity = s->capacity ? s->capacity * 2 : 32;
        Target *live = SDL_realloc(s->live, sizeof(Target) * capacity);
        if (!live) {
            s->failed = 1;
            return;
        }
        s->capacity = capacity;
        s->live = live;
    }
    Target *t = &s->live[s->count++];
    t->texture = texture;
    t->id = ++s->lastId;
    t->format = format;
    t->width = w;
    t->height = h;
}

static Target *find_target(CR_Passes *s, FNA3D_Texture *texture)
{
    for (int i = 0; i < s->count; i++) {
        if (s->live[i].texture == texture) return &s->live[i];
    }
    return NULL;
}

void CR_ForgetTarget(CR_Passes *s, FNA3D_Texture *texture)
{
    if (!s) return;
    Target *t = find_target(s, texture);
    if (!t) return;
    *t = s->live[--s->count];
    /* A recycled address must not turn a dangling binding into a live one. */
    for (int i = 0; i < s->boundCount; i++) {
        if (s->bound[i].texture == texture) s->bound[i].texture = NULL;
    }
}

void CR_BindTargets(CR_Passes *s, const FNA3D_RenderTargetBinding *targets, int count)
{
    if (!s) return;
    if (count < 0 || count > (int) SDL_arraysize(s->bound) || (count && !targets)) {
        s->failed = 1;
        return;
    }
    s->boundCount = count;
    if (count) SDL_memcpy(s->bound, targets, sizeof(*targets) * count);
}

/* Labels are metadata, not filenames. Keep CSV fields single-line and unquoted. */
static void copy_name(char dest[64], const char *src)
{
    int i = 0;
    if (src) {
        for (; i < 63 && src[i]; i++) {
            char c = src[i];
            dest[i] = (c < 32 || c > 126 || c == ',' || c == '"') ? '_' : c;
        }
    }
    dest[i] = 0;
}

void CR_Technique(CR_Passes *s, const char *name)
{
    if (s) copy_name(s->technique, name);
}

void CR_Draw(CR_Passes *s)
{
    if (!s) return;
    s->draws++;
    SDL_strlcpy(s->lastDraw, s->technique, sizeof(s->lastDraw));
}

void CR_Clear(CR_Passes *s, FNA3D_ClearOptions options)
{
    if (s && (options & FNA3D_CLEAROPTIONS_TARGET)) s->clears++;
}

void CR_ComputeOutputs(CR_Passes *s, Uint32 mask, Uint32 dispatches)
{
    if (!s) return;
    s->computeMask = mask;
    s->draws = mask ? dispatches : 0;
}

CR_Format CR_DescribeFormat(Uint32 format)
{
    static const CR_Format formats[] = {
        [FNA3D_SURFACEFORMAT_COLOR] = { "RGBA8", 4, 1 },
        [FNA3D_SURFACEFORMAT_COLORBGRA_EXT] = { "BGRA8", 4, 1 },
        [FNA3D_SURFACEFORMAT_COLORSRGB_EXT] = { "RGBA8_sRGB", 4, 1 },
        [FNA3D_SURFACEFORMAT_ALPHA8] = { "A8", 1, 1 },
        [FNA3D_SURFACEFORMAT_HALFSINGLE] = { "R16F", 1, 2 },
        [FNA3D_SURFACEFORMAT_HALFVECTOR2] = { "RG16F", 2, 2 },
        [FNA3D_SURFACEFORMAT_HALFVECTOR4] = { "RGBA16F", 4, 2 },
        [FNA3D_SURFACEFORMAT_HDRBLENDABLE] = { "HDR16F", 4, 2 },
        [FNA3D_SURFACEFORMAT_SINGLE] = { "R32F", 1, 4 },
        [FNA3D_SURFACEFORMAT_VECTOR2] = { "RG32F", 2, 4 },
        [FNA3D_SURFACEFORMAT_VECTOR4] = { "RGBA32F", 4, 4 }
    };
    CR_Format unsupported = {0};
    return format < SDL_arraysize(formats) ? formats[format] : unsupported;
}

static int observe(CR_Passes *s, FNA3D_Device *device, CR_Attachment *info)
{
    FNA3D_Texture *texture = NULL;
    int w, h;
    if (s->boundCount) {
        FNA3D_RenderTargetBinding *b = &s->bound[info->slot];
        Target *t = find_target(s, b->texture);
        if (!t || !b->texture || b->type != FNA3D_RENDERTARGET_TYPE_2D ||
            b->multiSampleCount > 1 || b->colorBuffer ||
            b->twod.width != t->width || b->twod.height != t->height) {
            SDL_SetError("Expected a live, single-sample 2D color attachment");
            return 0;
        }
        texture = t->texture;
        info->target = t->id;
        info->format = t->format;
        w = t->width;
        h = t->height;
    } else {
        FNA3D_GetBackbufferSize(device, &w, &h);
        info->format = FNA3D_GetBackbufferSurfaceFormat(device);
    }
    CR_Format format = CR_DescribeFormat(info->format);
    int stride = format.bytesPerChannel * format.channels;
    if (!stride || w <= 0 || h <= 0 || w > INT_MAX / h / stride) {
        SDL_SetError("Unsupported attachment %dx%d format %u", w, h, info->format);
        return 0;
    }
    info->width = w;
    info->height = h;
    return s->observe(s->user, device, texture, info, w * h * stride);
}

int CR_EndPass(CR_Passes *s, FNA3D_Device *device, Uint64 offset, CR_Boundary boundary, const char *marker)
{
    static const char prefix[] = "CR:pass ";
    if (!s) return 1;
    if (s->failed) {
        SDL_SetError("Could not track render targets");
        return 0;
    }
    if (boundary == CR_MARKER && (!marker || SDL_strncmp(marker, prefix, sizeof(prefix) - 1))) return 1;
    if (s->present >= s->first && (s->draws || s->clears || s->computeMask)) {
        CR_Attachment info = {0};
        info.command = offset;
        info.present = s->present;
        info.pass = s->ordinal++;
        info.draws = s->draws;
        info.clears = s->clears;
        info.boundary = boundary;
        const char *label = *s->label ? s->label : s->lastDraw;
        copy_name(info.name, *label ? label : (s->draws ? "Draw" : "Clear"));
        Uint32 slots = s->boundCount ? s->boundCount : 1;
        for (info.slot = 0; info.slot < slots; info.slot++) {
            if (s->computeMask && !(s->computeMask & (1u << info.slot))) continue;
            if (!observe(s, device, &info)) {
                SDL_LogError(SDL_LOG_CATEGORY_APPLICATION,
                    "Pass error: present %u pass %u (%s) slot %u: %s",
                    info.present, info.pass, info.name, info.slot, SDL_GetError());
                return 0;
            }
        }
    }
    s->draws = s->clears = s->computeMask = 0;
    s->lastDraw[0] = 0;
    if (boundary == CR_GPU_BEGIN) copy_name(s->label, marker);
    else copy_name(s->label, boundary == CR_MARKER ? marker + sizeof(prefix) - 1 : NULL);
    if (boundary == CR_RESET) s->boundCount = 0;
    if (boundary == CR_PRESENT) {
        s->present++;
        s->ordinal = 0;
    }
    return 1;
}

Uint8 *CR_ReadAttachment(FNA3D_Device *device, FNA3D_Texture *texture, const CR_Attachment *info, int length)
{
    if (!texture) {
        int w, h;
        return CR_ReadFrame(device, &w, &h);
    }
    Uint8 *pixels = SDL_malloc(length);
    if (!pixels) {
        SDL_OutOfMemory();
        return NULL;
    }
#ifdef CR_CAPTURE_LIBRARY
    /* Do not recursively record this diagnostic transfer. */
    device->GetTextureData2D(device->driverData, texture, 0, 0, info->width, info->height, 0, pixels, length);
#else
    FNA3D_GetTextureData2D(device, texture, 0, 0, info->width, info->height, 0, pixels, length);
#endif
    return pixels;
}

int CR_WriteIdentity(SDL_RWops *file, Uint32 first, const CR_Attachment *info, Uint64 dataOffset, int length)
{
    static const char *ends[] = { "", "bind", "reset", "present", "marker", "before_compute", "compute" };
    char row[320];
    int n = snprintf(row, sizeof(row), "%u,%u,%u,%u,%u,%s,%u,%u,%s,%u,%u,%s,%llu,%llu,%d",
        info->present - first, info->present, info->pass, info->slot, info->target, info->name,
        info->width, info->height, CR_DescribeFormat(info->format).name, info->draws, info->clears,
        ends[info->boundary], (unsigned long long) info->command, (unsigned long long) dataOffset, length);
    return n > 0 && (size_t) n < sizeof(row) && SDL_RWwrite(file, row, 1, n) == (size_t) n;
}
