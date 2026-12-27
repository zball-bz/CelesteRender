/* Resource transitions use the driver's existing layout tracker, including
 * transitions back to FNA sampling. A storage -> storage dependency is still
 * required when both dispatches use the same GENERAL layout. */
static void CRVK_ImageBarrier(VulkanRenderer *r, VulkanTexture *t, VulkanResourceAccessType access)
{
    if (access == RESOURCE_ACCESS_ANY_SHADER_READ_SAMPLED_IMAGE && t->resourceAccessType == access) return;
    VULKAN_INTERNAL_ImageMemoryBarrier(r, access, VK_IMAGE_ASPECT_COLOR_BIT,
        0, 1, 0, 1, 0, t->image, &t->resourceAccessType);
}

static void CRVK_BufferBarrier(VulkanRenderer *r, VulkanBuffer *b, VulkanResourceAccessType access)
{
    /* Unlike a vertex buffer, a storage buffer can go through fill -> copy
     * source -> dispatch output. A last-access-only barrier would forget the
     * fill after the intermediate read. Include both possible producers. */
    if (b->resourceAccessType != RESOURCE_ACCESS_NONE) {
        VkBufferMemoryBarrier barrier = {VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER};
        barrier.buffer = b->buffer;
        barrier.size = VK_WHOLE_SIZE;
        barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT | VK_ACCESS_SHADER_WRITE_BIT;
        barrier.dstAccessMask = AccessMap[access].accessMask;
        r->vkCmdPipelineBarrier(CRVK_Current(r)->commandBuffer,
            VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
            AccessMap[access].stageMask, 0, 0, NULL, 1, &barrier, 0, NULL);
    }
    b->resourceAccessType = access;
}

static void CRVK_EndGraphics(VulkanRenderer *r)
{
    if (r->shouldClearColorOnBeginPass || r->shouldClearDepthOnBeginPass || r->shouldClearStencilOnBeginPass)
        VULKAN_INTERNAL_BeginRenderPass(r);
    VULKAN_INTERNAL_MaybeEndRenderPass(r);
    r->needNewRenderPass = 1;
}

static CR_Result FNA3DCALL CRVK_BeginPass(CR_Context *ctx, const char *label)
{
    CR_CHECK(CRVK_Check(ctx));
    if (ctx->active) return CR_INVALID_STATE;
    if (!label || !*label) return CR_INVALID_ARGUMENT;
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    CRVK_EndGraphics(r);
    VULKAN_SetStringMarker(r->parentDevice->driverData, label);
    ctx->active = 1;
    CRVK_Unlock(r);
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_EndPass(CR_Context *ctx)
{
    CR_CHECK(CRVK_InPass(ctx));
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    /* A subsequent FNA draw may reuse the existing sampler binding. FNA
     * expects ALL sampleable outputs ready without an explicit rebind. */
    for (uint32_t i = 0; i < ctx->capacity; i++) {
        CR_Object *o = ctx->slots[i];
        if (!o || (o->type != CR_IMAGE && o->type != CR_BORROW)) continue;
        VulkanTexture *t = o->data.image;
        if (!t || !(t->imageCreateInfo.usage & VK_IMAGE_USAGE_SAMPLED_BIT)) continue;
        if (t->resourceAccessType == RESOURCE_ACCESS_COMPUTE_STORAGE ||
            t->resourceAccessType == RESOURCE_ACCESS_TRANSFER_WRITE ||
            t->resourceAccessType == RESOURCE_ACCESS_TRANSFER_READ) {
            CRVK_ImageBarrier(r, t, RESOURCE_ACCESS_ANY_SHADER_READ_SAMPLED_IMAGE);
        }
    }
    CRVK_EndBorrows(ctx);
    ctx->active = 0;
    CRVK_Unlock(r);
    return CR_OK;
}

static CR_Result CRVK_Range(CR_Object *o, uint32_t offset, uint32_t bytes, int allowStaging)
{
    if (!o || (o->type != CR_BUFFER && !(allowStaging && o->type == CR_STAGING))) return CR_INVALID_HANDLE;
    if (o->mapped) return CR_INVALID_STATE;
    if (!bytes || (bytes | offset) % 4 || offset > o->data.buffer->size ||
        bytes > o->data.buffer->size - offset) return CR_INVALID_ARGUMENT;
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_FillBuffer(CR_Context *ctx, CR_Handle id,
    uint32_t offset, uint32_t bytes, uint32_t value)
{
    CR_CHECK(CRVK_InPass(ctx));
    CR_Object *o = CRVK_Get(ctx, id);
    CR_CHECK(CRVK_Range(o, offset, bytes, 0));
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    CRVK_BufferBarrier(r, o->data.buffer, RESOURCE_ACCESS_TRANSFER_WRITE);
    r->vkCmdFillBuffer(CRVK_Current(r)->commandBuffer, o->data.buffer->buffer, offset, bytes, value);
    CRVK_Unlock(r);
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_UploadBuffer(CR_Context *ctx, CR_Handle id,
    uint32_t offset, uint32_t bytes, const void *data)
{
    CR_CHECK(CRVK_InPass(ctx));
    if (!data) return CR_INVALID_ARGUMENT;
    CR_Object *o = CRVK_Get(ctx, id);
    CR_CHECK(CRVK_Range(o, offset, bytes, 0));
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    CRVK_BufferBarrier(r, o->data.buffer, RESOURCE_ACCESS_TRANSFER_WRITE);
    /* vkCmdUpdateBuffer snapshots the input and accepts at most 64 KiB. */
    for (uint32_t pos = 0; pos < bytes;) {
        uint32_t chunk = SDL_min(bytes - pos, 65536u);
        r->vkCmdUpdateBuffer(CRVK_Current(r)->commandBuffer, o->data.buffer->buffer, offset + pos,
            chunk, (const uint8_t *) data + pos);
        pos += chunk;
    }
    CRVK_Unlock(r);
    return CR_OK;
}

static void CRVK_MarkCopy(VulkanRenderer *r, CR_Object *o)
{
    if (o->type != CR_STAGING) return;
    CRVK_BufferBarrier(r, o->data.buffer, RESOURCE_ACCESS_HOST_READ);
    o->fence.cb = CRVK_Current(r);
    o->fence.epoch = o->fence.cb->crEpoch;
}

static CR_Result FNA3DCALL CRVK_CopyBuffer(CR_Context *ctx, CR_Handle src, uint32_t srcOffset,
    CR_Handle dst, uint32_t dstOffset, uint32_t bytes)
{
    CR_CHECK(CRVK_InPass(ctx));
    CR_Object *source = CRVK_Get(ctx, src);
    CR_Object *target = CRVK_Get(ctx, dst);
    CR_CHECK(CRVK_Range(source, srcOffset, bytes, 0));
    CR_CHECK(CRVK_Range(target, dstOffset, bytes, 1));
    if (src == dst) return CR_INVALID_ARGUMENT;
    VulkanRenderer *r = ctx->renderer;
    VkBufferCopy region = {srcOffset, dstOffset, bytes};
    CRVK_Lock(r);
    CRVK_BufferBarrier(r, source->data.buffer, RESOURCE_ACCESS_TRANSFER_READ);
    CRVK_BufferBarrier(r, target->data.buffer, RESOURCE_ACCESS_TRANSFER_WRITE);
    r->vkCmdCopyBuffer(CRVK_Current(r)->commandBuffer, source->data.buffer->buffer,
        target->data.buffer->buffer, 1, &region);
    CRVK_MarkCopy(r, target);
    CRVK_Unlock(r);
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_CopyImage(CR_Context *ctx, CR_Handle src, CR_Handle dst)
{
    CR_CHECK(CRVK_InPass(ctx));
    VulkanTexture *a = CRVK_Image(ctx, src);
    VulkanTexture *b = CRVK_Image(ctx, dst);
    if (!a || !b) return CR_INVALID_HANDLE;
    if (a == b || a->surfaceFormat != b->surfaceFormat || a->dimensions.width != b->dimensions.width ||
        a->dimensions.height != b->dimensions.height) return CR_INVALID_ARGUMENT;
    if (!(a->imageCreateInfo.usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) ||
        !(b->imageCreateInfo.usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT)) return CR_UNSUPPORTED;
    if (a->resourceAccessType == RESOURCE_ACCESS_NONE) return CR_INVALID_STATE;
    VkImageCopy copy = {0};
    copy.srcSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    copy.srcSubresource.layerCount = 1;
    copy.dstSubresource = copy.srcSubresource;
    copy.extent = a->imageCreateInfo.extent;
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    CRVK_ImageBarrier(r, a, RESOURCE_ACCESS_TRANSFER_READ);
    CRVK_ImageBarrier(r, b, RESOURCE_ACCESS_TRANSFER_WRITE);
    r->vkCmdCopyImage(CRVK_Current(r)->commandBuffer, a->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
        b->image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &copy);
    CRVK_Unlock(r);
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_CopyImageToBuffer(CR_Context *ctx, CR_Handle src, CR_Handle dst, uint32_t offset)
{
    CR_CHECK(CRVK_InPass(ctx));
    VulkanTexture *image = CRVK_Image(ctx, src);
    CR_Object *target = CRVK_Get(ctx, dst);
    if (!image) return CR_INVALID_HANDLE;
    if (image->resourceAccessType == RESOURCE_ACCESS_NONE) return CR_INVALID_STATE;
    if (!(image->imageCreateInfo.usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT) ||
        Texture_GetBlockSize(image->colorFormat) != 1) return CR_UNSUPPORTED;
    uint32_t texel = Texture_GetFormatSize(image->colorFormat);
    uint64_t bytes = (uint64_t) image->dimensions.width * image->dimensions.height * texel;
    if (!texel || offset % texel || bytes > UINT32_MAX - 3u) return CR_INVALID_ARGUMENT;
    /* The buffer range is word-aligned; the image itself may end mid-word
     * (e.g. 5x3 R16F = 30 bytes). Never pad individual image rows. */
    uint32_t capacity = ((uint32_t) bytes + 3u) & ~3u;
    CR_CHECK(CRVK_Range(target, offset, capacity, 1));
    VkBufferImageCopy copy = {0};
    copy.bufferOffset = offset;
    copy.imageSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    copy.imageSubresource.layerCount = 1;
    copy.imageExtent = image->imageCreateInfo.extent;
    VulkanRenderer *r = ctx->renderer;
    CRVK_Lock(r);
    CRVK_ImageBarrier(r, image, RESOURCE_ACCESS_TRANSFER_READ);
    CRVK_BufferBarrier(r, target->data.buffer, RESOURCE_ACCESS_TRANSFER_WRITE);
    r->vkCmdCopyImageToBuffer(CRVK_Current(r)->commandBuffer, image->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
        target->data.buffer->buffer, 1, &copy);
    CRVK_MarkCopy(r, target);
    CRVK_Unlock(r);
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_Submit(CR_Context *ctx, CR_Handle *ticket)
{
    CR_CHECK(CRVK_Check(ctx));
    if (ctx->active) return CR_INVALID_STATE;
    if (!ticket) return CR_INVALID_ARGUMENT;
    CR_Object *o = CRVK_New(ctx, CR_TICKET);
    if (!o) return CR_OUT_OF_MEMORY;
    VulkanRenderer *r = ctx->renderer;
    SDL_LockMutex(r->passLock);
    CRVK_EndGraphics(r);
    o->fence.cb = CRVK_Current(r);
    o->fence.epoch = o->fence.cb->crEpoch;
    VULKAN_INTERNAL_FlushCommands(r, 0);
    int submitted = o->fence.cb->crSubmitted;
    SDL_UnlockMutex(r->passLock);
    if (!submitted) {
        CRVK_Drop(ctx, o);
        return CR_DRIVER_ERROR;
    }
    *ticket = o->id;
    return CR_OK;
}

/* A signalled command buffer can already have been recycled and submitted
 * again. The old ticket must never wait on the newer use of its VkFence. */
static CR_Result CRVK_Completion(VulkanRenderer *r, CR_Fence fence, uint64_t timeout)
{
    if (!fence.cb) return CR_INVALID_STATE;
    CRVK_Lock(r);
    CR_Result result = CR_OK;
    if (fence.cb->crEpoch == fence.epoch) {
        if (!fence.cb->crSubmitted) result = CR_NOT_READY;
        else if (timeout == 0) result = CRVK_Result(r->vkGetFenceStatus(r->logicalDevice, fence.cb->inFlightFence));
        else result = CRVK_Result(r->vkWaitForFences(r->logicalDevice, 1, &fence.cb->inFlightFence, VK_TRUE, timeout));
    }
    CRVK_Unlock(r);
    return result;
}

static CR_Result FNA3DCALL CRVK_Wait(CR_Context *ctx, CR_Handle ticket, uint64_t timeout)
{
    CR_CHECK(CRVK_Check(ctx));
    CR_Object *o = CRVK_Get(ctx, ticket);
    if (!o || o->type != CR_TICKET) return CR_INVALID_HANDLE;
    return CRVK_Completion(ctx->renderer, o->fence, timeout);
}

static CR_Result FNA3DCALL CRVK_Poll(CR_Context *ctx, CR_Handle ticket)
{
    return CRVK_Wait(ctx, ticket, 0);
}

static CR_Result FNA3DCALL CRVK_MapReadback(CR_Context *ctx, CR_Handle id, const void **data)
{
    CR_CHECK(CRVK_Check(ctx));
    if (!data) return CR_INVALID_ARGUMENT;
    CR_Object *o = CRVK_Get(ctx, id);
    if (!o || o->type != CR_STAGING) return CR_INVALID_HANDLE;
    if (o->mapped) return CR_INVALID_STATE;
    CR_CHECK(CRVK_Completion(ctx->renderer, o->fence, 0));
    *data = FNA3D_Memory_GetHostPointer(o->data.buffer->usedRegion, 0);
    if (!*data) return CR_DRIVER_ERROR;
    o->mapped = 1;
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_UnmapReadback(CR_Context *ctx, CR_Handle id)
{
    CR_CHECK(CRVK_Check(ctx));
    CR_Object *o = CRVK_Get(ctx, id);
    if (!o || o->type != CR_STAGING) return CR_INVALID_HANDLE;
    if (!o->mapped) return CR_INVALID_STATE;
    o->mapped = 0;
    return CR_OK;
}
