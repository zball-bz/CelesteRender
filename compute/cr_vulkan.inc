/* Included once by the staged Vulkan driver. Keep all native objects here;
 * the public API and the replay player never see driver-private pointers. */
#include <limits.h>
#include <string.h>

typedef enum { CR_IMAGE, CR_BORROW, CR_BUFFER, CR_STAGING, CR_KERNEL, CR_TICKET } CR_Type;

typedef struct {
    VulkanCommandBuffer *cb;
    uint64_t epoch;
} CR_Fence;

typedef struct {
    VkPipeline pipeline;
    VkPipelineLayout layout;
    VkDescriptorSetLayout setLayout;
    uint32_t count, pushBytes;
    CR_Layout bindings[CR_MAX_BINDINGS];
} CR_Kernel;

struct CR_Object {
    CR_Type type;
    CR_Handle id;
    CR_Object *next;
    union {
        VulkanTexture *image;
        VulkanBuffer *buffer;
        CR_Kernel kernel;
    } data;
    CR_Fence fence;
    uint8_t mapped;
};

struct CR_Pool {
    VkDescriptorPool pool;
    uint32_t used;
    CR_Pool *next;
};

struct CR_Context {
    VulkanRenderer *renderer;
    CR_Caps caps;
    CR_Object **slots;
    uint32_t capacity;
    uint32_t formats[FNA3D_SURFACEFORMAT_BC7SRGB_EXT + 1];
    CR_Object *borrows;
    uint8_t active;
#ifdef CR_CAPTURE_LIBRARY
    uint32_t writtenTargets, dispatches;
#endif
};

/* Never alias a recycled slot or a handle from another live device. */
static SDL_atomic_t crGeneration;

static CR_Object *CRVK_New(CR_Context *ctx, CR_Type type)
{
    uint32_t index = 0;
    while (index < ctx->capacity && ctx->slots[index]) index++;
    if (index == ctx->capacity) {
        uint32_t capacity = ctx->capacity ? ctx->capacity * 2 : 32;
        if (capacity <= ctx->capacity || capacity > SIZE_MAX / sizeof(CR_Object *)) return NULL;
        CR_Object **slots = SDL_realloc(ctx->slots, capacity * sizeof(*slots));
        if (!slots) return NULL;
        SDL_memset(slots + index, 0, (capacity - index) * sizeof(*slots));
        ctx->slots = slots;
        ctx->capacity = capacity;
    }
    CR_Object *object = SDL_calloc(1, sizeof(*object));
    if (!object) return NULL;
    uint32_t generation = (uint32_t) SDL_AtomicAdd(&crGeneration, 1);
    object->id = ((uint64_t) generation << 32) | (index + 1);
    object->type = type;
    ctx->slots[index] = object;
    return object;
}

static CR_Object *CRVK_Get(CR_Context *ctx, CR_Handle id)
{
    uint32_t index = (uint32_t) id - 1;
    CR_Object *object = index < ctx->capacity ? ctx->slots[index] : NULL;
    return object && object->id == id ? object : NULL;
}

static void CRVK_Drop(CR_Context *ctx, CR_Object *object)
{
    ctx->slots[(uint32_t) object->id - 1] = NULL;
    SDL_free(object);
}

static CR_Result CRVK_Check(CR_Context *ctx)
{
    if (!ctx) return CR_INVALID_ARGUMENT;
    return ctx->renderer->crThread == SDL_ThreadID() ? CR_OK : CR_WRONG_THREAD;
}

#define CR_CHECK(call) do { CR_Result status_ = (call); if (status_ != CR_OK) return status_; } while (0)

static CR_Result CRVK_Result(VkResult status)
{
    switch (status) {
    case VK_SUCCESS: return CR_OK;
    case VK_ERROR_OUT_OF_HOST_MEMORY:
    case VK_ERROR_OUT_OF_DEVICE_MEMORY: return CR_OUT_OF_MEMORY;
    case VK_ERROR_DEVICE_LOST: return CR_DEVICE_LOST;
    case VK_TIMEOUT: return CR_TIMEOUT;
    case VK_NOT_READY: return CR_NOT_READY;
    default:
        FNA3D_LogError("CelesteRender: Vulkan compute error %d", (int) status);
        return CR_DRIVER_ERROR;
    }
}

static VulkanCommandBuffer *CRVK_Current(VulkanRenderer *renderer)
{
    return (VulkanCommandBuffer *) FNA3D_CommandBuffer_GetCurrent(renderer->commandBuffers);
}

/* Follow FNA's lock order. Do not keep a mutex across calls into a mod. */
static void CRVK_Lock(VulkanRenderer *renderer)
{
    SDL_LockMutex(renderer->passLock);
    FNA3D_CommandBuffer_LockForRendering(renderer->commandBuffers);
}

static void CRVK_Unlock(VulkanRenderer *renderer)
{
    FNA3D_CommandBuffer_UnlockFromRendering(renderer->commandBuffers);
    SDL_UnlockMutex(renderer->passLock);
}

static void CRVK_DestroyKernel(VulkanRenderer *r, CR_Kernel *kernel)
{
    r->vkDestroyPipeline(r->logicalDevice, kernel->pipeline, NULL);
    r->vkDestroyPipelineLayout(r->logicalDevice, kernel->layout, NULL);
    r->vkDestroyDescriptorSetLayout(r->logicalDevice, kernel->setLayout, NULL);
}

/* FNA invokes this on recycling a completed command buffer. Neither descriptor
 * sets nor released pipelines can be reused while the GPU is reading them. */
static void CRVK_Reset(VulkanRenderer *renderer, VulkanCommandBuffer *cb, uint8_t destroy)
{
    cb->crSubmitted = 0;
    cb->crEpoch++;
    CR_Pool *pool = cb->crPools;
    while (pool) {
        CR_Pool *next = pool->next;
        if (destroy) {
            renderer->vkDestroyDescriptorPool(renderer->logicalDevice, pool->pool, NULL);
            SDL_free(pool);
        } else if (pool->used) {
            renderer->vkResetDescriptorPool(renderer->logicalDevice, pool->pool, 0);
            pool->used = 0;
        }
        pool = next;
    }
    while (cb->crRetired) {
        CR_Object *retired = cb->crRetired;
        cb->crRetired = retired->next;
        CRVK_DestroyKernel(renderer, &retired->data.kernel);
        SDL_free(retired);
    }
}

static void CRVK_Forget(VulkanTexture *texture)
{
    if (texture->crBorrow) texture->crBorrow->data.image = NULL;
    texture->crBorrow = NULL;
    texture->crOwner = NULL;
}

static void CRVK_EndBorrows(CR_Context *ctx)
{
    while (ctx->borrows) {
        CR_Object *borrow = ctx->borrows;
        ctx->borrows = borrow->next;
        if (borrow->data.image) borrow->data.image->crBorrow = NULL;
        CRVK_Drop(ctx, borrow);
    }
}

/* Called after Finish, before the FNA allocator and graphics caches go away. */
static void CRVK_Shutdown(VulkanRenderer *renderer)
{
    CR_Context *ctx = renderer->crContext;
    if (!ctx) return;
    CRVK_EndBorrows(ctx);
    for (uint32_t i = 0; i < ctx->capacity; i++) {
        CR_Object *o = ctx->slots[i];
        if (!o) continue;
        switch (o->type) {
        case CR_KERNEL: CRVK_DestroyKernel(renderer, &o->data.kernel); break;
        case CR_IMAGE: VULKAN_INTERNAL_DestroyTexture(renderer, o->data.image); break;
        case CR_BUFFER:
        case CR_STAGING: VULKAN_INTERNAL_DestroyBuffer(renderer, o->data.buffer); break;
        default: break;
        }
        SDL_free(o);
    }
    SDL_free(ctx->slots);
    SDL_free(ctx);
    renderer->crContext = NULL;
}

static CR_Result FNA3DCALL CRVK_Release(CR_Context *ctx, CR_Handle id)
{
    CR_CHECK(CRVK_Check(ctx));
    CR_Object *o = CRVK_Get(ctx, id);
    if (!o) return CR_INVALID_HANDLE;
    if (o->mapped || ctx->active || o->type == CR_BORROW) return CR_INVALID_STATE;
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    ctx->slots[(uint32_t) id - 1] = NULL;
    if (o->type == CR_KERNEL) {
        VulkanCommandBuffer *cb = CRVK_Current(r);
        o->next = cb->crRetired;
        cb->crRetired = o;
    } else {
        if (o->type == CR_BUFFER || o->type == CR_STAGING) {
            FNA3D_BufferHandle *buffer = (FNA3D_BufferHandle *) o->data.buffer;
            FNA3D_CommandBuffer_AddDisposeBuffers(r->commandBuffers, &buffer, 1);
        } else if (o->type == CR_IMAGE) {
            FNA3D_CommandBuffer_AddDisposeTexture(r->commandBuffers, (FNA3D_Texture *) o->data.image);
        }
        SDL_free(o);
    }
    CRVK_Unlock(r);
    return CR_OK;
}

static int CRVK_Fits(VulkanRenderer *r, uint32_t fmt, VkImageUsageFlags flags, uint32_t w, uint32_t h)
{
    VkImageFormatProperties properties;
    return r->vkGetPhysicalDeviceImageFormatProperties(r->physicalDevice, XNAToVK_SurfaceFormat[fmt],
        VK_IMAGE_TYPE_2D, VK_IMAGE_TILING_OPTIMAL, flags, 0, &properties) == VK_SUCCESS &&
        w <= properties.maxExtent.width && h <= properties.maxExtent.height;
}

static uint8_t CRVK_StorageTarget(VulkanRenderer *r, FNA3D_SurfaceFormat format, int32_t w, int32_t h)
{
    uint32_t mask = (uint32_t) SDL_AtomicGet(&r->crTargetFormats);
    return (uint32_t) format < 32 && (mask & (1u << format)) &&
        CRVK_Fits(r, format, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
            VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, w, h);
}

static CR_Result FNA3DCALL CRVK_QueryFormat(CR_Context *ctx, uint32_t format, uint32_t *usage)
{
    CR_CHECK(CRVK_Check(ctx));
    if (!usage || format >= SDL_arraysize(ctx->formats)) return CR_INVALID_ARGUMENT;
    *usage = ctx->formats[format];
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_SetTargetStorage(CR_Context *ctx, uint32_t format, uint32_t enable)
{
    uint32_t flags;
    CR_CHECK(CRVK_QueryFormat(ctx, format, &flags));
    if (enable > 1 || format >= 32) return CR_INVALID_ARGUMENT;
    if ((flags & (CR_IMAGE_STORAGE | CR_IMAGE_COLOR)) != (CR_IMAGE_STORAGE | CR_IMAGE_COLOR))
        return CR_UNSUPPORTED;
    SDL_atomic_t *value = &ctx->renderer->crTargetFormats;
    uint32_t mask = (uint32_t) SDL_AtomicGet(value);
    SDL_AtomicSet(value, (int) (enable ? (mask | (1u << format)) : (mask & ~(1u << format))));
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_CreateImage(CR_Context *ctx, uint32_t format,
    uint32_t width, uint32_t height, CR_Handle *image)
{
    uint32_t flags;
    CR_CHECK(CRVK_QueryFormat(ctx, format, &flags));
    if (!image || !width || !height) return CR_INVALID_ARGUMENT;
    if (!(flags & CR_IMAGE_STORAGE)) return CR_UNSUPPORTED;
    VulkanRenderer *r = ctx->renderer;
    VkImageUsageFlags usage = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
        VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    if (!CRVK_Fits(r, format, usage, width, height)) return CR_UNSUPPORTED;
    CR_Object *o = CRVK_New(ctx, CR_IMAGE);
    if (!o) return CR_OUT_OF_MEMORY;
    VkComponentMapping identity = {0};
    VulkanTexture *t = SDL_calloc(1, sizeof(*t));
    if (!t || VULKAN_INTERNAL_CreateTexture(r, width, height, 1, 0, 0, VK_SAMPLE_COUNT_1_BIT,
        1, XNAToVK_SurfaceFormat[format], identity, VK_IMAGE_ASPECT_COLOR_BIT, VK_IMAGE_TYPE_2D, usage, t) != 1) {
        if (t && t->usedRegion) VULKAN_INTERNAL_DestroyTexture(r, t);
        else SDL_free(t);
        CRVK_Drop(ctx, o);
        return CR_OUT_OF_MEMORY;
    }
    t->colorFormat = (FNA3D_SurfaceFormat) format;
    o->data.image = t;
    *image = o->id;
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_CreateBuffer(CR_Context *ctx, uint32_t type, uint32_t bytes, CR_Handle *buffer)
{
    CR_CHECK(CRVK_Check(ctx));
    if (!buffer || !bytes || bytes % 4 || (type != CR_BUFFER_STORAGE && type != CR_BUFFER_READBACK))
        return CR_INVALID_ARGUMENT;
    int staging = type == CR_BUFFER_READBACK;
    CR_Object *o = CRVK_New(ctx, staging ? CR_STAGING : CR_BUFFER);
    if (!o) return CR_OUT_OF_MEMORY;
    /* Readbacks are dedicated, persistently mapped coherent allocations. They
     * must not move during a map or when the renderer defragments storage. */
    o->data.buffer = VULKAN_INTERNAL_CreateBuffer(ctx->renderer, bytes, RESOURCE_ACCESS_NONE,
        staging ? VK_BUFFER_USAGE_TRANSFER_DST_BIT : VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, !staging, staging);
    if (!o->data.buffer) {
        CRVK_Drop(ctx, o);
        return CR_OUT_OF_MEMORY;
    }
    *buffer = o->id;
    return CR_OK;
}

static CR_Result CRVK_InPass(CR_Context *ctx)
{
    CR_CHECK(CRVK_Check(ctx));
    return ctx->active ? CR_OK : CR_INVALID_STATE;
}

static CR_Result FNA3DCALL CRVK_BorrowTexture(CR_Context *ctx, FNA3D_Texture *texture, CR_Handle *image)
{
    CR_CHECK(CRVK_InPass(ctx));
    VulkanTexture *t = (VulkanTexture *) texture;
    if (!image || !t) return CR_INVALID_ARGUMENT;
    if (t->external || t->crOwner != ctx->renderer->parentDevice || t->layerCount != 1 ||
        t->levelCount != 1 || t->imageCreateInfo.imageType != VK_IMAGE_TYPE_2D ||
        t->imageCreateInfo.samples != VK_SAMPLE_COUNT_1_BIT) return CR_UNSUPPORTED;
    if (!t->crBorrow) {
        CR_Object *o = CRVK_New(ctx, CR_BORROW);
        if (!o) return CR_OUT_OF_MEMORY;
        o->next = ctx->borrows;
        ctx->borrows = o;
        o->data.image = t;
        t->crBorrow = o;
    }
    *image = t->crBorrow->id;
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_BorrowColorTarget(CR_Context *ctx, uint32_t slot, CR_Handle *image)
{
    CR_CHECK(CRVK_InPass(ctx));
    VulkanRenderer *r = ctx->renderer;
    if (slot >= (uint32_t) r->nextRenderPassColorAttachmentCount || slot >= MAX_RENDERTARGET_BINDINGS)
        return CR_INVALID_ARGUMENT;
    if (r->nextRenderPassColorMultiSampleAttachments[slot]) return CR_UNSUPPORTED;
    return CRVK_BorrowTexture(ctx, (FNA3D_Texture *) r->nextRenderPassColorAttachments[slot], image);
}

static CR_Result FNA3DCALL CRVK_BorrowBackbuffer(CR_Context *ctx, CR_Handle *image)
{
    CR_CHECK(CRVK_InPass(ctx));
    if (ctx->renderer->fauxBackbufferMultiSampleCount > 1) return CR_UNSUPPORTED;
    return CRVK_BorrowTexture(ctx, (FNA3D_Texture *) ctx->renderer->fauxBackbufferColor.handle, image);
}

static VulkanTexture *CRVK_Image(CR_Context *ctx, CR_Handle handle)
{
    CR_Object *o = CRVK_Get(ctx, handle);
    return o && (o->type == CR_IMAGE || o->type == CR_BORROW) ? o->data.image : NULL;
}

static CR_Result FNA3DCALL CRVK_DescribeImage(CR_Context *ctx, CR_Handle id, CR_ImageInfo *info)
{
    CR_CHECK(CRVK_Check(ctx));
    if (!info) return CR_INVALID_ARGUMENT;
    VulkanTexture *t = CRVK_Image(ctx, id);
    if (!t) return CR_INVALID_HANDLE;
    VkImageUsageFlags usage = t->imageCreateInfo.usage;
    info->width = t->dimensions.width;
    info->height = t->dimensions.height;
    info->format = t->colorFormat;
    info->usage = 0;
    if (usage & VK_IMAGE_USAGE_SAMPLED_BIT)
        info->usage |= ctx->formats[t->colorFormat] & (CR_IMAGE_LINEAR | CR_IMAGE_SAMPLED);
    if (usage & VK_IMAGE_USAGE_STORAGE_BIT) info->usage |= CR_IMAGE_STORAGE;
    if (usage & VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT) info->usage |= CR_IMAGE_COLOR;
    if (usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) info->usage |= CR_IMAGE_COPY_SRC;
    if (usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT) info->usage |= CR_IMAGE_COPY_DST;
    return CR_OK;
}

#include "cr_commands.inc"
#include "cr_dispatch.inc"
#ifdef CR_CAPTURE_LIBRARY
#include "record_gpu.inc"
#endif
#include "cr_interface.inc"

#undef CR_CHECK
