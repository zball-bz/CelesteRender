/* End-to-end ABI tests: actual Vulkan dispatches, no game or display loop. */
#include <SDL.h>
#include <math.h>
#include "CelesteRender.h"
#include "down4.h"
#include "affine_spv.h"

#define CHECK(expression) do { if (!(expression)) { \
    SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "compute_fixture:%d: %s", __LINE__, #expression); return 0; \
} } while (0)
#define OK(call) do { CR_Result result_ = (call); if (result_ != CR_OK) { \
    SDL_LogError(SDL_LOG_CATEGORY_APPLICATION, "compute_fixture:%d: %s returned %d", __LINE__, #call, result_); return 0; \
} } while (0)

static int SDLCALL wrong_thread(void *arg)
{
    CR_ComputeAPI *api = arg;
    uint32_t usage;
    return api->QueryFormat(api->context, FNA3D_SURFACEFORMAT_COLOR, &usage);
}

static int buffers(CR_ComputeAPI *api)
{
    CR_Context *ctx = api->context;
    enum { N = 16385, BYTES = N * 4, ROUNDS = 67 };
    static uint32_t values[N];
    CR_Handle a, b, staging, kernel, first;
    CR_Layout layout[] = {{1, CR_STORAGE_BUFFER_READ, 0}, {4, CR_STORAGE_BUFFER_WRITE, 0}};
    CR_KernelDesc program = {affine_spv, sizeof(affine_spv), "main", layout, 2, 12};
    program.entry = "not_main";
    CHECK(api->CreateKernel(ctx, &program, &kernel) == CR_INVALID_ARGUMENT);
    program.entry = "main";
    layout[1].binding = 1;
    CHECK(api->CreateKernel(ctx, &program, &kernel) == CR_INVALID_ARGUMENT);
    layout[1].binding = 4;
    OK(api->CreateKernel(ctx, &program, &kernel));
    OK(api->CreateBuffer(ctx, CR_BUFFER_STORAGE, BYTES, &a));
    OK(api->CreateBuffer(ctx, CR_BUFFER_STORAGE, BYTES, &b));
    OK(api->CreateBuffer(ctx, CR_BUFFER_READBACK, BYTES + 4, &staging));
    const void *mapped;
    CHECK(api->MapReadback(ctx, staging, &mapped) == CR_INVALID_STATE);
    CHECK(api->FillBuffer(ctx, a, 0, BYTES, 0) == CR_INVALID_STATE);

    OK(api->BeginPass(ctx, "fixture.affine"));
    CHECK(api->BeginPass(ctx, "nested") == CR_INVALID_STATE);
    CHECK(api->Submit(ctx, &first) == CR_INVALID_STATE);
    for (uint32_t i = 0; i < N; ++i) values[i] = i;
    OK(api->UploadBuffer(ctx, a, 0, BYTES, values));
    SDL_memset(values, 0, sizeof(values)); /* caller memory is not retained */
    OK(api->FillBuffer(ctx, b, 0, BYTES, 0x12345678));
    OK(api->CopyBuffer(ctx, b, 0, staging, 0, 4));
    CHECK(api->CopyBuffer(ctx, a, 0, b, 4, BYTES) == CR_INVALID_ARGUMENT);
    uint32_t push[] = {N, 3, 7};
    CR_Binding bindings[] = {{a, 0, BYTES}, {b, 0, BYTES}};
    CR_Dispatch dispatch = {kernel, {(N + 63) / 64, 1, 1}, 2, bindings, push, sizeof(push)};
    dispatch.groups[0] = 0;
    CHECK(api->Dispatch(ctx, &dispatch) == CR_INVALID_ARGUMENT);
    dispatch.groups[0] = (N + 63) / 64;
    bindings[1].resource = a;
    CHECK(api->Dispatch(ctx, &dispatch) == CR_INVALID_ARGUMENT);
    bindings[1].resource = b;
    dispatch.pushBytes = 8;
    CHECK(api->Dispatch(ctx, &dispatch) == CR_INVALID_ARGUMENT);
    dispatch.pushBytes = sizeof(push);
    for (int i = 0; i < ROUNDS; ++i) {
        push[2] = 7 + i;
        OK(api->Dispatch(ctx, &dispatch));
        CR_Handle tmp = bindings[0].resource;
        bindings[0].resource = bindings[1].resource;
        bindings[1].resource = tmp;
    }
    OK(api->CopyBuffer(ctx, bindings[0].resource, 0, staging, 4, BYTES));
    OK(api->EndPass(ctx));
    CHECK(api->MapReadback(ctx, staging, &mapped) == CR_NOT_READY);
    /* Release before submit: backing objects must survive the in-flight work. */
    OK(api->Release(ctx, kernel));
    OK(api->Release(ctx, a));
    OK(api->Release(ctx, b));
    OK(api->Submit(ctx, &first));
    CHECK(api->Release(ctx, a) == CR_INVALID_HANDLE);
    CR_Result ready = api->Poll(ctx, first);
    CHECK(ready == CR_NOT_READY || ready == CR_OK);
    OK(api->Wait(ctx, first, UINT64_C(5000000000)));
    OK(api->MapReadback(ctx, staging, &mapped));
    CHECK(api->Release(ctx, staging) == CR_INVALID_STATE);
    CHECK(api->MapReadback(ctx, staging, &mapped) == CR_INVALID_STATE);
    const uint32_t *words = mapped;
    CHECK(words[0] == 0x12345678u);
    for (uint32_t i = 0; i < N; i++) {
        uint32_t reference = i;
        for (int j = 0; j < ROUNDS; ++j) reference = reference * 3u + 7u + j;
        CHECK(words[i + 1] == reference);
    }
    OK(api->UnmapReadback(ctx, staging));
    OK(api->Release(ctx, staging));

    /* Multiple frames without Present. Retain a ticket across fence reuse. */
    CR_Handle slots[3], tickets[3];
    OK(api->CreateBuffer(ctx, CR_BUFFER_STORAGE, 4, &a));
    for (int i = 0; i < 3; i++) OK(api->CreateBuffer(ctx, CR_BUFFER_READBACK, 4, &slots[i]));
    for (uint32_t i = 0; i < 12; i++) {
        uint32_t slot = i % 3;
        if (i >= 3) {
            OK(api->Wait(ctx, tickets[slot], UINT64_C(5000000000)));
            OK(api->MapReadback(ctx, slots[slot], &mapped));
            CHECK(*(const uint32_t *) mapped == i - 3);
            OK(api->UnmapReadback(ctx, slots[slot]));
            OK(api->Release(ctx, tickets[slot]));
        }
        OK(api->BeginPass(ctx, "fixture.ring"));
        OK(api->FillBuffer(ctx, a, 0, 4, i));
        OK(api->CopyBuffer(ctx, a, 0, slots[slot], 0, 4));
        OK(api->EndPass(ctx));
        OK(api->Submit(ctx, &tickets[slot]));
        OK(api->Poll(ctx, first));
    }
    for (int i = 0; i < 3; i++) {
        OK(api->Wait(ctx, tickets[i], UINT64_C(5000000000)));
        OK(api->MapReadback(ctx, slots[i], &mapped));
        CHECK(*(const uint32_t *) mapped == (uint32_t) (9 + i));
        OK(api->UnmapReadback(ctx, slots[i]));
        OK(api->Release(ctx, slots[i]));
        OK(api->Release(ctx, tickets[i]));
    }
    OK(api->Release(ctx, first));
    OK(api->Release(ctx, a));
    return 1;
}

static int capture_color(FNA3D_Device *device, CR_ComputeAPI *api)
{
    CR_Context *ctx = api->context;
    CR_Handle image, staging, ticket, borrowed;
    OK(api->CreateImage(ctx, FNA3D_SURFACEFORMAT_COLOR, 80, 64, &image));
    OK(api->CreateBuffer(ctx, CR_BUFFER_READBACK, 80 * 64 * 4, &staging));
    FNA3D_Viewport viewport = {0, 0, 80, 64, 0, 1};
    FNA3D_SetViewport(device, &viewport);
    FNA3D_Vec4 color = {1, 0, 1, 0};
    FNA3D_Clear(device, FNA3D_CLEAROPTIONS_TARGET, &color, 1, 0);
    OK(api->BeginPass(ctx, "fixture.pending_clear"));
    OK(api->BorrowBackbuffer(ctx, &borrowed));
    OK(api->CopyImage(ctx, borrowed, image));
    OK(api->CopyImageToBuffer(ctx, image, staging, 0));
    OK(api->EndPass(ctx));
    CR_ImageInfo info;
    CHECK(api->DescribeImage(ctx, borrowed, &info) == CR_INVALID_HANDLE);
    OK(api->Submit(ctx, &ticket));
    OK(api->Wait(ctx, ticket, UINT64_C(5000000000)));
    const void *pixels;
    OK(api->MapReadback(ctx, staging, &pixels));
    for (int i = 0; i < 80 * 64; i++) {
        const uint8_t *p = (const uint8_t *) pixels + i * 4;
        CHECK(p[0] == 255 && p[1] == 0 && p[2] == 255 && p[3] == 0);
    }
    OK(api->UnmapReadback(ctx, staging));
    OK(api->Release(ctx, staging));
    OK(api->Release(ctx, ticket));
    OK(api->Release(ctx, image));
    return 1;
}

static int narrow_readback(FNA3D_Device *device, CR_ComputeAPI *api)
{
    /* A tightly packed 5x3 R16F image is 30 bytes, but buffer ranges and
     * the destination offset are aligned to four bytes. No per-row padding. */
    uint16_t source[15];
    for (int i = 0; i < 15; i++) source[i] = (uint16_t) (0x3400 + i);
    FNA3D_Texture *texture = FNA3D_CreateTexture2D(device, FNA3D_SURFACEFORMAT_HALFSINGLE, 5, 3, 1, 0);
    FNA3D_SetTextureData2D(device, texture, 0, 0, 5, 3, 0, source, sizeof(source));
    CR_Context *ctx = api->context;
    CR_Handle image, stage, ticket;
    OK(api->CreateBuffer(ctx, CR_BUFFER_READBACK, 36, &stage));
    OK(api->BeginPass(ctx, "fixture.narrow"));
    OK(api->BorrowTexture(ctx, texture, &image));
    CHECK(api->CopyImageToBuffer(ctx, image, stage, 2) == CR_INVALID_ARGUMENT);
    CHECK(api->CopyImageToBuffer(ctx, image, stage, 8) == CR_INVALID_ARGUMENT);
    OK(api->CopyImageToBuffer(ctx, image, stage, 4));
    OK(api->EndPass(ctx));
    FNA3D_AddDisposeTexture(device, texture);
    OK(api->Submit(ctx, &ticket));
    OK(api->Wait(ctx, ticket, UINT64_C(5000000000)));
    const void *data;
    OK(api->MapReadback(ctx, stage, &data));
    CHECK(!SDL_memcmp((const uint8_t *) data + 4, source, sizeof(source)));
    OK(api->UnmapReadback(ctx, stage));
    OK(api->Release(ctx, stage));
    OK(api->Release(ctx, ticket));
    return 1;
}

static int down4(FNA3D_Device *device, CR_ComputeAPI *api, int w, int h, int direct)
{
    const FNA3D_SurfaceFormat format = FNA3D_SURFACEFORMAT_HALFVECTOR4;
    uint16_t input[19 * 17 * 4], output[5 * 5 * 4];
    CHECK(w <= 19 && h <= 17);
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            uint16_t *p = input + 4 * (y * w + x);
            p[0] = x % 4 == 0 ? 0x4000 : 0; /* 2.0 */
            p[1] = y % 4 == 0 ? 0xb800 : 0; /* -0.5 */
            p[2] = 0x3c00;                   /* 1.0 */
            p[3] = (x + y) & 1 ? 0x3c00 : 0;
        }
    }
    CR_Down4 reducer;
    OK(api->SetTargetStorage(api->context, format, 0));
    OK(CR_InitDown4(&reducer, device, direct));
    FNA3D_Texture *src = FNA3D_CreateTexture2D(device, format, w, h, 1, 0);
    FNA3D_SetTextureData2D(device, src, 0, 0, w, h, 0, input, w * h * 8);
    int dw = (w + 3) / 4, dh = (h + 3) / 4;
    FNA3D_RenderTargetBinding target = {0};
    target.twod.width = dw;
    target.twod.height = dh;
    target.levelCount = 1;
    target.texture = FNA3D_CreateTexture2D(device, format, dw, dh, 1, 1);
    /* Enabling storage after allocation cannot upgrade the old target. */
    OK(api->SetTargetStorage(api->context, format, 1));
    FNA3D_SetRenderTargets(device, &target, 1, NULL, FNA3D_DEPTHFORMAT_NONE, 1);
    CR_Extent4 extent = {w, h, dw, dh + 1};
    int copied;
    CHECK(CR_RunDown4(&reducer, src, &extent, &copied) == CR_INVALID_ARGUMENT);
    extent.dstHeight = dh;
    OK(CR_RunDown4(&reducer, src, &extent, &copied));
    CHECK(copied == !direct);
    FNA3D_SetRenderTargets(device, NULL, 0, NULL, FNA3D_DEPTHFORMAT_NONE, 1);
    FNA3D_GetTextureData2D(device, target.texture, 0, 0, dw, dh, 0, output, dw * dh * 8);
    for (int y = 0; y < dh; y++) {
        for (int x = 0; x < dw; x++) {
            int nx = SDL_min(4, w - 4 * x), ny = SDL_min(4, h - 4 * y);
            double expected[] = {2.0 / nx, -0.5 / ny, 1.0, (double) (nx * ny / 2) / (nx * ny)};
            for (int c = 0; c < 4; c++) {
                uint16_t bits = output[4 * (y * dw + x) + c];
                int exponent = (bits >> 10) & 31;
                CHECK(exponent != 31);
                double value = !exponent ? (bits & 1023) / 16777216.0 :
                    ldexp(1024 + (bits & 1023), exponent - 25);
                if (bits & 0x8000) value = -value;
                /* Allow either native half rounding mode for thirds. */
                CHECK(fabs(value - expected[c]) <= fabs(expected[c]) / 1024.0);
            }
        }
    }
    FNA3D_AddDisposeTexture(device, target.texture);
    FNA3D_AddDisposeTexture(device, src);
    CR_DestroyDown4(&reducer);
    return 1;
}

static int run(FNA3D_Device *device)
{
    CR_ComputeAPI api;
    CHECK(CR_GetInterface(device, 0, sizeof(api), &api) == CR_UNSUPPORTED);
    CHECK(CR_GetInterface(device, CR_COMPUTE_ABI, 4, &api) == CR_INVALID_ARGUMENT);
    OK(CR_GetInterface(device, CR_COMPUTE_ABI, sizeof(api), &api));
    CHECK(api.abi == CR_COMPUTE_ABI && api.size == sizeof(api) && api.context && api.caps.maxInvocations >= 64);
    SDL_Thread *thread = SDL_CreateThread(wrong_thread, "CR wrong thread", &api);
    CHECK(thread != NULL);
    int result;
    SDL_WaitThread(thread, &result);
    CHECK(result == CR_WRONG_THREAD);
    CHECK(buffers(&api));
    CHECK(capture_color(device, &api));
    CHECK(narrow_readback(device, &api));
    CHECK(down4(device, &api, 19, 17, 1));
    CHECK(down4(device, &api, 11, 7, 0));
    CHECK(down4(device, &api, 1, 9, 1));
    CHECK(down4(device, &api, 2, 1, 0));
    return 1;
}

int main(int argc, char **argv)
{
    SDL_SetMainReady();
    SDL_SetHintWithPriority("FNA3D_FORCE_DRIVER", "Vulkan", SDL_HINT_OVERRIDE);
    int record = argc == 2 && !SDL_strcmp(argv[1], "--record");
    if (!record) SDL_SetHintWithPriority("FNA3D_DISABLE_TRACING", "1", SDL_HINT_OVERRIDE);
    if (SDL_Init(SDL_INIT_VIDEO) < 0) return 1;
    FNA3D_PresentationParameters pp = {0};
    pp.backBufferWidth = 80;
    pp.backBufferHeight = 64;
    pp.presentationInterval = FNA3D_PRESENTINTERVAL_IMMEDIATE;
    pp.renderTargetUsage = FNA3D_RENDERTARGETUSAGE_PRESERVECONTENTS;
    pp.deviceWindowHandle = SDL_CreateWindow("Compute fixture", 0, 0, 80, 64,
        SDL_WINDOW_HIDDEN | FNA3D_PrepareWindowAttributes());
    if (!pp.deviceWindowHandle) return 1;
    FNA3D_Device *device = FNA3D_CreateDevice(&pp, 0);
    int ok = device && run(device);
    if (ok && record) FNA3D_SwapBuffers(device, NULL, NULL, pp.deviceWindowHandle);
    if (device) FNA3D_DestroyDevice(device);
    SDL_DestroyWindow(pp.deviceWindowHandle);
    SDL_Quit();
    if (ok) SDL_Log("PASS: compute ABI, buffer chain, asynchronous ring, pending clear and Down4");
    return !ok;
}
