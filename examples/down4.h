#pragma once

#include "CelesteRender.h"

/* Optional example consumer. No renderer internals, game assets or readbacks. */
typedef struct {
    CR_ComputeAPI api;
    CR_Handle kernel;
    struct {
        uint32_t width, height;
        CR_Handle image;
    } scratch[16];
} CR_Down4;

typedef struct {
    uint32_t srcWidth, srcHeight, dstWidth, dstHeight;
} CR_Extent4;

CR_Result CR_InitDown4(CR_Down4 *state, FNA3D_Device *device, int direct);
CR_Result CR_RunDown4(CR_Down4 *state, FNA3D_Texture *source, const CR_Extent4 *extent, int *copied);
void CR_DestroyDown4(CR_Down4 *state);
