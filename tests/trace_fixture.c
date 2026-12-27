/* No Celeste installation, shader pack or external test assets required. */
#include <SDL.h>
#include <FNA3D.h>
#include <math.h>

static void present(FNA3D_Device *device, SDL_Window *window, float red, float green, float blue)
{
    FNA3D_Vec4 color = {red, green, blue, 1.0f};
    FNA3D_Clear(device, FNA3D_CLEAROPTIONS_TARGET, &color, 1.0f, 0);
    FNA3D_SwapBuffers(device, NULL, NULL, window);
}

static FNA3D_RenderTargetBinding target(FNA3D_Device *device, FNA3D_SurfaceFormat format, int w, int h)
{
    FNA3D_RenderTargetBinding binding = {0};
    binding.twod.width = w;
    binding.twod.height = h;
    binding.levelCount = 1;
    binding.texture = FNA3D_CreateTexture2D(device, format, w, h, 1, 1);
    return binding;
}

static void bind(FNA3D_Device *device, FNA3D_RenderTargetBinding *targets, int count)
{
    FNA3D_SetRenderTargets(device, targets, count, NULL, FNA3D_DEPTHFORMAT_NONE, 1);
}

static void clear(FNA3D_Device *device, const char *marker, float r, float g, float b, float a)
{
    FNA3D_Vec4 color = {r, g, b, a};
    FNA3D_SetStringMarker(device, marker);
    FNA3D_Clear(device, FNA3D_CLEAROPTIONS_TARGET, &color, 1, 0);
}

int main(int argc, char **argv)
{
    int passes = argc > 1;
    int changed = passes && !SDL_strcmp(argv[1], "changed");
    SDL_SetMainReady();
    SDL_SetHintWithPriority("FNA3D_FORCE_DRIVER", "Vulkan", SDL_HINT_OVERRIDE);
    if (SDL_Init(SDL_INIT_VIDEO) < 0) return 1;
    FNA3D_PresentationParameters pp = {0};
    pp.backBufferWidth = 80;
    pp.backBufferHeight = 64;
    pp.presentationInterval = FNA3D_PRESENTINTERVAL_IMMEDIATE;
    pp.renderTargetUsage = FNA3D_RENDERTARGETUSAGE_PRESERVECONTENTS;
    SDL_Window *window = SDL_CreateWindow("Replay fixture", 0, 0, 80, 64,
        SDL_WINDOW_HIDDEN | FNA3D_PrepareWindowAttributes());
    if (!window) return 1;
    pp.deviceWindowHandle = window;
    FNA3D_Device *device = FNA3D_CreateDevice(&pp, 0);
    if (!device) return 1;

    /* This resource pre-dates the first reference. Unbind it even though there is no draw. */
    Uint32 texels[4] = {0, 0xffffffff, 0x11223344, 0x55667788};
    FNA3D_Texture *texture = FNA3D_CreateTexture2D(device, FNA3D_SURFACEFORMAT_COLOR, 2, 2, 1, 0);
    FNA3D_SetTextureData2D(device, texture, 0, 0, 2, 2, 0, texels, sizeof(texels));
    FNA3D_RenderTargetBinding colors[2], hdr;
    if (passes) {
        colors[0] = target(device, FNA3D_SURFACEFORMAT_COLOR, 8, 4);
        colors[1] = target(device, FNA3D_SURFACEFORMAT_COLOR, 8, 4);
        hdr = target(device, FNA3D_SURFACEFORMAT_HALFVECTOR4, 8, 4);
        bind(device, colors, 1);
        clear(device, "CR:pass Warmup", 0, 0, 1, 1);
        if (!SDL_strcmp(argv[1], "trigger")) {
            char *path = NULL;
            if (SDL_asprintf(&path, "%s/start", SDL_getenv("CELESTERENDER_CAPTURE")) < 0) return 1;
            SDL_RWops *signal = SDL_RWFromFile(path, "wb");
            SDL_free(path);
            if (!signal || SDL_RWclose(signal)) return 1;
        }
        bind(device, NULL, 0);
    }
    present(device, window, 0, 0, 0);

    FNA3D_SamplerState sampler = {0};
    FNA3D_VerifySampler(device, 0, texture, &sampler);
    FNA3D_VerifySampler(device, 0, NULL, &sampler);
    FNA3D_AddDisposeTexture(device, texture);
    if (passes) {
        bind(device, colors, 2);
        /* Both variants have identical visible frames. Only hidden alpha and
         * a value outside [0,1] change, before these outputs are discarded. */
        clear(device, "CR:pass Layers", 1, 0, 0, changed ? 1.0f / 255.0f : 0);
        FNA3D_SetStringMarker(device, "not a boundary");
        clear(device, "CR:pass Reuse", 0, 1, 0, 1);
        bind(device, &hdr, 1);
        clear(device, "CR:pass Fluence", changed ? 2.25f : 2.0f, -0.5f, 0.125f, 1);
        bind(device, NULL, 0);
        FNA3D_AddDisposeTexture(device, colors[0].texture);
        FNA3D_AddDisposeTexture(device, colors[1].texture);
        FNA3D_AddDisposeTexture(device, hdr.texture);
    }
    present(device, window, 1, 0, 0);
    if (passes) {
        /* A recycled FNA trace slot must get a fresh target ID. */
        FNA3D_RenderTargetBinding next = target(device, FNA3D_SURFACEFORMAT_SINGLE, 8, 4);
        bind(device, &next, 1);
        clear(device, "CR:pass Height", !SDL_strcmp(argv[1], "invalid") ? INFINITY : -3.0f, 0, 0, 0);
        /* Exercise an odd row pitch, or exceed the test's 1 MiB budget. */
        int large = !SDL_strcmp(argv[1], "oversize");
        FNA3D_RenderTargetBinding narrow = target(device, FNA3D_SURFACEFORMAT_HALFSINGLE,
            large ? 1024 : 5, large ? 512 : 3);
        bind(device, &narrow, 1);
        clear(device, "CR:pass Narrow", 0.0625f, 0, 0, 0);
        bind(device, NULL, 0);
        FNA3D_AddDisposeTexture(device, next.texture);
        FNA3D_AddDisposeTexture(device, narrow.texture);
    }
    present(device, window, 1, 1.0f / 255.0f, 0);

    pp.backBufferWidth = 96;
    pp.backBufferHeight = 72;
    SDL_SetWindowSize(window, 96, 72);
    FNA3D_ResetBackbuffer(device, &pp);
    present(device, window, 0, 0, 1);
    present(device, window, 1, 1, 1); /* Not part of the requested range. */

    FNA3D_DestroyDevice(device);
    SDL_DestroyWindow(window);
    SDL_Quit();
    return 0;
}
