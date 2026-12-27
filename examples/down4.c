#include "down4.h"
#include "down4_spv.h"

#include <string.h>

#define HALF4 FNA3D_SURFACEFORMAT_HALFVECTOR4

CR_Result CR_InitDown4(CR_Down4 *state, FNA3D_Device *device, int direct)
{
    memset(state, 0, sizeof(*state));
    CR_ComputeAPI *api = &state->api;
    CR_Result result = CR_GetInterface(device, CR_COMPUTE_ABI, sizeof(*api), api);
    if (result != CR_OK) return result;
    const CR_Layout layout[] = {{0, CR_SAMPLE_POINT, HALF4}, {1, CR_STORAGE_IMAGE_WRITE, HALF4}};
    const CR_KernelDesc desc = {down4_spv, sizeof(down4_spv), "main", layout, 2, 8};
    result = api->CreateKernel(api->context, &desc, &state->kernel);
    if (result != CR_OK) return result;
    /* This is a policy on future allocations, NOT a change to existing images. */
    if (direct) {
        result = api->SetTargetStorage(api->context, HALF4, 1);
        if (result != CR_OK) CR_DestroyDown4(state);
    }
    return result;
}

/* Existing RTs may lack STORAGE usage. Cache one scratch image per 4x size
 * class and copy back on the GPU, so the original FNA object remains valid. */
static CR_Result scratch(CR_Down4 *state, const CR_ImageInfo *dst, CR_Handle *out, CR_Handle *retire)
{
    unsigned slot = 0;
    uint32_t size = dst->width > dst->height ? dst->width : dst->height;
    while (size > 1) {
        size = (size + 3) / 4;
        slot++;
    }
    if (slot >= sizeof(state->scratch) / sizeof(state->scratch[0])) return CR_UNSUPPORTED;
    if (state->scratch[slot].width != dst->width || state->scratch[slot].height != dst->height) {
        CR_Handle next;
        CR_Result result = state->api.CreateImage(state->api.context, HALF4, dst->width, dst->height, &next);
        if (result != CR_OK) return result;
        *retire = state->scratch[slot].image;
        state->scratch[slot].image = next;
        state->scratch[slot].width = dst->width;
        state->scratch[slot].height = dst->height;
    }
    *out = state->scratch[slot].image;
    return CR_OK;
}

static CR_Result reduce(CR_Down4 *state, FNA3D_Texture *source, const CR_Extent4 *size,
    int *copied, CR_Handle *retire)
{
    CR_ComputeAPI *api = &state->api;
    CR_Context *ctx = api->context;
    CR_Handle src, dst;
    CR_ImageInfo a, b;
    CR_Result result = api->BorrowTexture(ctx, source, &src);
    if (result != CR_OK) return result;
    result = api->BorrowColorTarget(ctx, 0, &dst);
    if (result != CR_OK) return result;
    result = api->DescribeImage(ctx, src, &a);
    if (result != CR_OK) return result;
    result = api->DescribeImage(ctx, dst, &b);
    if (result != CR_OK) return result;
    if (src == dst || a.format != HALF4 || b.format != HALF4 ||
        (a.width + 3) / 4 != b.width || (a.height + 3) / 4 != b.height ||
        a.width != size->srcWidth || a.height != size->srcHeight ||
        b.width != size->dstWidth || b.height != size->dstHeight) return CR_INVALID_ARGUMENT;

    CR_Handle output = dst;
    *copied = !(b.usage & CR_IMAGE_STORAGE);
    if (*copied) {
        result = scratch(state, &b, &output, retire);
        if (result != CR_OK) return result;
    }
    CR_Binding bindings[] = {{src, 0, 0}, {output, 0, 0}};
    uint32_t push[] = {a.width, a.height};
    CR_Dispatch dispatch = {state->kernel, {(b.width + 7) / 8, (b.height + 7) / 8, 1},
        2, bindings, push, sizeof(push)};
    result = api->Dispatch(ctx, &dispatch);
    if (result == CR_OK && *copied) result = api->CopyImage(ctx, output, dst);
    return result;
}

CR_Result CR_RunDown4(CR_Down4 *state, FNA3D_Texture *source, const CR_Extent4 *extent, int *copied)
{
    CR_ComputeAPI *api = &state->api;
    CR_Handle retire = 0;
    CR_Result result = api->BeginPass(api->context, "Down4");
    if (result != CR_OK) return result;
    result = reduce(state, source, extent, copied, &retire);
    CR_Result end = api->EndPass(api->context);
    if (retire) api->Release(api->context, retire);
    return result == CR_OK ? end : result;
}

void CR_DestroyDown4(CR_Down4 *state)
{
    for (unsigned i = 0; i < sizeof(state->scratch) / sizeof(state->scratch[0]); ++i) {
        if (state->scratch[i].image) state->api.Release(state->api.context, state->scratch[i].image);
    }
    if (state->kernel) state->api.Release(state->api.context, state->kernel);
    memset(state, 0, sizeof(*state));
}
