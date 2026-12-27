#ifndef CELESTERENDER_H
#define CELESTERENDER_H

#include <stdint.h>
#include "FNA3D.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Optional FNA3D extension. Look up CR_GetInterface dynamically on a stock
 * installation. Nothing in this ABI is a Vulkan handle or a command buffer. */
#define CR_COMPUTE_ABI 1u
#define CR_MAX_BINDINGS 16u
typedef struct CR_Context CR_Context;
typedef uint64_t CR_Handle; /* zero is never valid; scoped to one device */
typedef int32_t CR_Result;

enum {
    CR_OK = 0,
    CR_NOT_READY = 1,
    CR_TIMEOUT = 2,
    CR_UNSUPPORTED = -1,
    CR_INVALID_ARGUMENT = -2,
    CR_INVALID_HANDLE = -3,
    CR_INVALID_STATE = -4,
    CR_WRONG_THREAD = -5,
    CR_OUT_OF_MEMORY = -6,
    CR_DEVICE_LOST = -7,
    CR_DRIVER_ERROR = -8
};

typedef struct CR_Caps {
    uint32_t maxGroups[3], maxLocalSize[3];
    uint32_t maxInvocations, maxSharedBytes, maxPushBytes;
    uint32_t maxSampledImages, maxStorageImages, maxStorageBuffers;
    uint32_t maxBufferRange, bufferAlignment;
} CR_Caps;

enum {
    CR_IMAGE_SAMPLED = 1u,
    CR_IMAGE_LINEAR = 2u,
    CR_IMAGE_STORAGE = 4u,
    CR_IMAGE_COLOR = 8u,
    CR_IMAGE_COPY_SRC = 16u,
    CR_IMAGE_COPY_DST = 32u
};

typedef struct CR_ImageInfo {
    uint32_t width, height, format, usage; /* format is FNA3D_SurfaceFormat */
} CR_ImageInfo;

enum {
    CR_SAMPLE_POINT = 1,    /* combined image + clamp sampler */
    CR_SAMPLE_LINEAR,
    CR_STORAGE_IMAGE_READ,
    CR_STORAGE_IMAGE_WRITE,
    CR_STORAGE_IMAGE_RW,
    CR_STORAGE_BUFFER_READ,
    CR_STORAGE_BUFFER_WRITE,
    CR_STORAGE_BUFFER_RW
};

enum { CR_BUFFER_STORAGE = 1, CR_BUFFER_READBACK = 2 };

typedef struct CR_Layout {
    uint32_t binding; /* shader binding in descriptor set 0 */
    uint32_t kind;
    uint32_t format;  /* exact image format, zero for a buffer */
} CR_Layout;

typedef struct CR_KernelDesc {
    const uint32_t *spirv;
    uint32_t codeBytes;
    const char *entry;
    const CR_Layout *layout;
    uint32_t bindingCount, pushBytes;
} CR_KernelDesc;

typedef struct CR_Binding {
    CR_Handle resource;
    uint32_t offset, bytes; /* byte range for buffers, both zero for images */
} CR_Binding;

typedef struct CR_Dispatch {
    CR_Handle kernel;
    uint32_t groups[3];
    uint32_t bindingCount;
    const CR_Binding *bindings; /* same order as CR_KernelDesc.layout */
    const void *pushData;
    uint32_t pushBytes;
} CR_Dispatch;

/* Use on the device's render thread. All input arrays are consumed during
 * each call. EndPass is required even after a rejected dispatch. */
typedef struct CR_ComputeAPI {
    uint32_t abi, size;
    CR_Context *context;
    CR_Caps caps;
    CR_Result (FNA3DCALL *QueryFormat)(CR_Context *, uint32_t format, uint32_t *usage);
    /* Opt specific future single-level FNA render targets into storage use.
     * Existing images never change usage. Check DescribeImage after borrowing. */
    CR_Result (FNA3DCALL *SetTargetStorage)(CR_Context *, uint32_t format, uint32_t enable);
    CR_Result (FNA3DCALL *CreateKernel)(CR_Context *, const CR_KernelDesc *, CR_Handle *kernel);
    CR_Result (FNA3DCALL *CreateImage)(CR_Context *, uint32_t format, uint32_t width, uint32_t height, CR_Handle *image);
    CR_Result (FNA3DCALL *CreateBuffer)(CR_Context *, uint32_t type, uint32_t bytes, CR_Handle *buffer);
    CR_Result (FNA3DCALL *Release)(CR_Context *, CR_Handle); /* owned resources and tickets */

    CR_Result (FNA3DCALL *BeginPass)(CR_Context *, const char *label);
    /* Borrows are non-owning and expire at EndPass. Pass only live FNA objects. */
    CR_Result (FNA3DCALL *BorrowTexture)(CR_Context *, FNA3D_Texture *, CR_Handle *image);
    CR_Result (FNA3DCALL *BorrowColorTarget)(CR_Context *, uint32_t slot, CR_Handle *image);
    CR_Result (FNA3DCALL *BorrowBackbuffer)(CR_Context *, CR_Handle *image);
    CR_Result (FNA3DCALL *DescribeImage)(CR_Context *, CR_Handle, CR_ImageInfo *);
    CR_Result (FNA3DCALL *Dispatch)(CR_Context *, const CR_Dispatch *);
    CR_Result (FNA3DCALL *FillBuffer)(CR_Context *, CR_Handle, uint32_t offset, uint32_t bytes, uint32_t value);
    CR_Result (FNA3DCALL *UploadBuffer)(CR_Context *, CR_Handle, uint32_t offset, uint32_t bytes, const void *data);
    CR_Result (FNA3DCALL *CopyBuffer)(CR_Context *, CR_Handle src, uint32_t srcOffset,
        CR_Handle dst, uint32_t dstOffset, uint32_t bytes);
    CR_Result (FNA3DCALL *CopyImage)(CR_Context *, CR_Handle src, CR_Handle dst);
    CR_Result (FNA3DCALL *CopyImageToBuffer)(CR_Context *, CR_Handle src, CR_Handle dst, uint32_t dstOffset);
    CR_Result (FNA3DCALL *EndPass)(CR_Context *);

    /* Submit the recorded prefix without Present. No ticket is required for
     * GPU-only chains. A successful map is valid until UnmapReadback. */
    CR_Result (FNA3DCALL *Submit)(CR_Context *, CR_Handle *ticket);
    CR_Result (FNA3DCALL *Poll)(CR_Context *, CR_Handle ticket);
    CR_Result (FNA3DCALL *Wait)(CR_Context *, CR_Handle ticket, uint64_t timeoutNs);
    CR_Result (FNA3DCALL *MapReadback)(CR_Context *, CR_Handle buffer, const void **data);
    CR_Result (FNA3DCALL *UnmapReadback)(CR_Context *, CR_Handle buffer);
} CR_ComputeAPI;

FNA3DAPI CR_Result FNA3DCALL CR_GetInterface(FNA3D_Device *device, uint32_t abi,
    uint32_t tableBytes, CR_ComputeAPI *out);

#ifdef __cplusplus
}
#endif
#endif
