/* Minimal C ABI for a managed mod using the same Down4 consumer as replay.
 * Build as a separate example library; the FNA3D ABI stays unchanged. */
#include "down4.h"
#include <stdlib.h>

FNA3DAPI CR_Result FNA3DCALL CR_ExampleCreate(FNA3D_Device *device, CR_Down4 **out)
{
    if (!out) return CR_INVALID_ARGUMENT;
    CR_Down4 *state = calloc(1, sizeof(*state));
    if (!state) return CR_OUT_OF_MEMORY;
    CR_Result result = CR_InitDown4(state, device, 1);
    if (result == CR_OK) *out = state;
    else free(state);
    return result;
}

FNA3DAPI CR_Result FNA3DCALL CR_ExampleReduce(CR_Down4 *state, FNA3D_Texture *source,
    uint32_t width, uint32_t height, int32_t *usedCopy)
{
    if (!state || !source || !usedCopy || !width || !height) return CR_INVALID_ARGUMENT;
    CR_Extent4 extent = {width, height, (width + 3) / 4, (height + 3) / 4};
    int copied = 0;
    CR_Result result = CR_RunDown4(state, source, &extent, &copied);
    *usedCopy = copied;
    return result;
}

FNA3DAPI void FNA3DCALL CR_ExampleDestroy(CR_Down4 *state, int32_t deviceAlive)
{
    if (!state) return;
    if (deviceAlive) CR_DestroyDown4(state);
    free(state);
}
