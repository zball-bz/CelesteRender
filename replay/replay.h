#pragma once
#include "passes.h"
#include "down4.h"
#include "gpu.h"

typedef struct {
    CR_Handle recorded, live;
} CR_Id;

typedef struct {
    const char *input, *output;
    Uint32 first, count, present;
    Uint32 tolerance, checked, failures, peak;
    Uint32 frame;
    int single, show, dumpAll;
    SDL_RWops *report;
    CR_Passes *passes;
    SDL_RWops *references, *passReport;
    const char *passFilter;
    Uint32 attachments, seen, passChecked, passFailed;
    double atol, rtol, maxByteError, maxFloatError;
    int framesOnly;
    int computeDown4, copyDown4, replaceDraw;
    CR_Down4 down4;
    FNA3D_Texture *source;
    CR_Extent4 size;
    Uint32 replaced, copies, down4Outputs;
    SDL_RWops *dispatchReport;
    CR_ComputeAPI gpu;
    CR_Id *ids;
    Uint32 idCount, gpuOps, executedOps, recordedDispatches;
} CR_Replay;

int CR_PlayCompute(CR_Replay *run, FNA3D_Device *device, Uint64 command, const CR_GpuRecord *record,
    const Uint8 *payload, FNA3D_Texture **textures, Uint64 textureCount);

struct MOJOSHADER_effect;
int CR_InitReplacement(CR_Replay *run, FNA3D_Device *device);
int CR_SelectEffect(CR_Replay *run, const struct MOJOSHADER_effect *effect, uint32_t pass);
int CR_ReplaceDraw(CR_Replay *run, Uint64 command, FNA3D_PrimitiveType primitive, int count, int targets);
int CR_ReplacementComplete(CR_Replay *run);

int CR_Play(CR_Replay *run, SDL_RWops *stream);
int CR_CheckFrame(CR_Replay *run, FNA3D_Device *device, SDL_Window *window);
int CR_CheckAttachment(void *user, FNA3D_Device *device, FNA3D_Texture *texture,
    const CR_Attachment *info, int length);
int CR_PassesComplete(CR_Replay *run);
#define CR_REPORT_FIELDS CR_CSV_FIELDS ",mae,max_error,changed_pixels,pixels_over_tolerance,nonfinite_channels" \
    ",first_x,first_y,first_channel,expected,actual\n"
