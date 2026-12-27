#pragma once

#include <SDL.h>
#include "CelesteRender.h"

/* v3 adds one length-delimited opcode to FNA's command stream. No native
 * pointers or driver handles; replay remaps the opaque API ids to fresh ones. */
#define CR_MARK_GPU 58
#define CR_MANIFEST_V3 "CelesteRender 3\nfirst %u\nframes %u\nbytes %llu\ncrc32 %08x\n" \
    "attachments %u\npass_bytes %llu\npass_crc32 %08x\ngpu_ops %u\n"

enum {
    GPU_TARGET_STORAGE = 1, GPU_KERNEL, GPU_IMAGE, GPU_BUFFER, GPU_RELEASE,
    GPU_BEGIN, GPU_TEXTURE, GPU_TARGET, GPU_BACKBUFFER, GPU_DISPATCH,
    GPU_FILL, GPU_UPLOAD, GPU_COPY_BUFFER, GPU_COPY_IMAGE, GPU_IMAGE_TO_BUFFER,
    GPU_END, GPU_SUBMIT
};

typedef struct {
    uint32_t op, bytes;
    CR_Handle id;
    union {
        uint64_t words[3]; /* fixed size also on 32-bit builds */
        uint64_t textureIndex;
        uint32_t slot;
        struct { uint32_t format, enable; } storage;
        struct { uint32_t codeBytes, bindingCount, pushBytes; } kernel;
        struct { uint32_t format, width, height; } image;
        struct { uint32_t type, bytes; } buffer;
        struct { uint32_t groups[3], bindingCount, pushBytes; } dispatch;
        struct { uint32_t offset, bytes, value; } write;
        struct { CR_Handle src; uint32_t srcOffset, dstOffset, bytes; } copy;
        struct { uint32_t mask, dispatches; } end;
    } args;
} CR_GpuRecord;
SDL_COMPILE_TIME_ASSERT(gpu_record_size, sizeof(CR_GpuRecord) == 40);
SDL_COMPILE_TIME_ASSERT(gpu_binding_size, sizeof(CR_Binding) == 16);
SDL_COMPILE_TIME_ASSERT(gpu_layout_size, sizeof(CR_Layout) == 12);

#ifdef CR_CAPTURE_LIBRARY
typedef struct { const void *data; uint32_t bytes; } CR_Payload;
int CR_Tracing(void);
void CR_TraceGPU(FNA3D_Device *device, CR_GpuRecord *record,
    FNA3D_Texture *texture, const CR_Payload *payload);
void CR_CaptureGpuOp(void);
#endif
