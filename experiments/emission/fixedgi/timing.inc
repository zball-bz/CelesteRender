/* Single-device, offscreen lab build ONLY. Included after cr_vulkan.inc.
 * These offscreen-only helpers deliberately do not change the public compute ABI. */
static VkQueryPool materialQuery = VK_NULL_HANDLE;
static PFN_vkCmdWriteTimestamp materialStamp;
static uint64_t materialMask;
static double materialPeriod;

FNA3DAPI CR_Result FNA3DCALL LabTimestamp(CR_Context *ctx, int slot) {
    CR_Result ok = CRVK_Check(ctx);
    if (ok != CR_OK)
        return ok;
    VulkanRenderer *r = ctx->renderer;
    if (slot < 0 || slot >= 24)
        return CR_INVALID_ARGUMENT;
    if (!materialQuery) {
        VkPhysicalDeviceProperties props;
        VkQueueFamilyProperties *families;
        VkQueryPoolCreateInfo qi = {VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
        uint32_t count, bits;
        r->vkGetPhysicalDeviceProperties(r->physicalDevice, &props);
        r->vkGetPhysicalDeviceQueueFamilyProperties(r->physicalDevice, &count, NULL);
        if (!count || r->queueFamilyIndex >= count)
            return CR_UNSUPPORTED;
        families = SDL_malloc(count * sizeof(*families));
        if (!families)
            return CR_OUT_OF_MEMORY;
        r->vkGetPhysicalDeviceQueueFamilyProperties(r->physicalDevice, &count, families);
        bits = families[r->queueFamilyIndex].timestampValidBits;
        SDL_free(families);
        materialStamp =
            (PFN_vkCmdWriteTimestamp)r->vkGetDeviceProcAddr(r->logicalDevice, "vkCmdWriteTimestamp");
        if (!bits || !materialStamp || props.limits.timestampPeriod <= 0)
            return CR_UNSUPPORTED;
        materialPeriod = props.limits.timestampPeriod * 1.e-6; /* ns -> ms */
        materialMask = UINT64_MAX >> (64 - bits);
        qi.queryType = VK_QUERY_TYPE_TIMESTAMP;
        qi.queryCount = 24;
        if (r->vkCreateQueryPool(r->logicalDevice, &qi, NULL, &materialQuery) != VK_SUCCESS)
            return CR_DRIVER_ERROR;
    }
    CRVK_Lock(r);
    VkCommandBuffer cb = CRVK_Current(r)->commandBuffer;
    if (!slot)
        r->vkCmdResetQueryPool(cb, materialQuery, 0, 24);
    materialStamp(cb, slot ? VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
                  materialQuery, (uint32_t)slot);
    CRVK_Unlock(r);
    return CR_OK;
}

FNA3DAPI void FNA3DCALL LabClockRelease(CR_Context *ctx) {
    if (materialQuery) {
        VulkanRenderer *r = ctx->renderer;
        r->vkDeviceWaitIdle(r->logicalDevice);
        r->vkDestroyQueryPool(r->logicalDevice, materialQuery, NULL);
        materialQuery = VK_NULL_HANDLE;
    }
}

/* Marker times inside one normally submitted graphics command buffer. */
FNA3DAPI CR_Result FNA3DCALL FixedSpans(CR_Context *ctx, int count, double *ms) {
    uint64_t times[24];
    VulkanRenderer *r = ctx->renderer;
    if (!materialQuery || !ms || count < 1 || count >= 24)
        return CR_INVALID_STATE;
    if (r->vkGetQueryPoolResults(r->logicalDevice, materialQuery, 0, count + 1, sizeof(times), times,
                                 sizeof(uint64_t), VK_QUERY_RESULT_64_BIT) != VK_SUCCESS)
        return CR_DRIVER_ERROR;
    for (int j = 0; j < count; j++)
        ms[j] = ((times[j + 1] - times[j]) & materialMask) * materialPeriod;
    return CR_OK;
}
