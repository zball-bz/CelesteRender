#pragma once

#include "frames.h"

/* Same FNA commands as v1; append a separately checksummed attachment stream. */
#define CR_MANIFEST_V2 "CelesteRender 2\nfirst %u\nframes %u\nbytes %llu\ncrc32 %08x\n" \
    "attachments %u\npass_bytes %llu\npass_crc32 %08x\n"

typedef enum { CR_BIND = 1, CR_RESET, CR_PRESENT, CR_MARKER, CR_GPU_BEGIN, CR_GPU_END } CR_Boundary;

/* A fixed-size, pointer-free v2 record, followed by tightly packed pixels. */
typedef struct {
    Uint64 command;
    Uint32 present, pass, slot, target;
    Uint32 width, height, format;
    Uint32 draws, clears, boundary;
    char name[64];
} CR_Attachment;
SDL_COMPILE_TIME_ASSERT(attachment_layout, sizeof(CR_Attachment) == 112);

typedef struct {
    const char *name;
    int channels, bytesPerChannel; /* 1 = UNORM8, 2 = float16, 4 = float32 */
} CR_Format;

typedef struct CR_Passes CR_Passes;
typedef int (*CR_Observe)(void *user, FNA3D_Device *device, FNA3D_Texture *texture,
    const CR_Attachment *info, int length);

/* The live tracer and the decoder drive the same logical state machine. */
CR_Passes *CR_NewPasses(Uint32 first, CR_Observe observe, void *user);
void CR_FreePasses(CR_Passes *state);
void CR_ArmPasses(CR_Passes *state, Uint32 first);
void CR_RegisterTarget(CR_Passes *state, FNA3D_Texture *texture, FNA3D_SurfaceFormat format, int w, int h);
void CR_ForgetTarget(CR_Passes *state, FNA3D_Texture *texture);
void CR_BindTargets(CR_Passes *state, const FNA3D_RenderTargetBinding *targets, int count);
void CR_Technique(CR_Passes *state, const char *name);
void CR_Draw(CR_Passes *state);
void CR_Clear(CR_Passes *state, FNA3D_ClearOptions options);
void CR_ComputeOutputs(CR_Passes *state, Uint32 mask, Uint32 dispatches);
int CR_EndPass(CR_Passes *state, FNA3D_Device *device, Uint64 offset, CR_Boundary boundary, const char *marker);

CR_Format CR_DescribeFormat(Uint32 format);
Uint8 *CR_ReadAttachment(FNA3D_Device *device, FNA3D_Texture *texture, const CR_Attachment *info, int length);
#define CR_CSV_FIELDS "frame,present,pass,slot,target,name,width,height,format,draws,clears,end,command_offset,data_offset,bytes"
int CR_WriteIdentity(SDL_RWops *file, Uint32 first, const CR_Attachment *info, Uint64 dataOffset, int length);

#ifdef CR_CAPTURE_LIBRARY
/* Like FNA3D's trace itself, access only while holding traceLock. */
extern CR_Passes *CR_recording;
void CR_CaptureBoundary(FNA3D_Device *device, Uint32 pending, CR_Boundary boundary, const char *marker);
#endif
