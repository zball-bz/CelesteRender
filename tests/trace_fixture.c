/* No Celeste installation, shader pack or external test assets required. */
#include <SDL.h>
#include <FNA3D.h>

static void present(FNA3D_Device *device, SDL_Window *window, float red, float green, float blue)
{
    FNA3D_Vec4 color = {red, green, blue, 1.0f};
    FNA3D_Clear(device, FNA3D_CLEAROPTIONS_TARGET, &color, 1.0f, 0);
    FNA3D_SwapBuffers(device, NULL, NULL, window);
}

int main(void)
{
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
    present(device, window, 0, 0, 0);

    FNA3D_SamplerState sampler = {0};
    FNA3D_VerifySampler(device, 0, texture, &sampler);
    FNA3D_VerifySampler(device, 0, NULL, &sampler);
    FNA3D_AddDisposeTexture(device, texture);
    present(device, window, 1, 0, 0);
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
