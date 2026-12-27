static CR_Result CRVK_Initialize(VulkanRenderer *r)
{
    if (!r->vkCmdDispatch || !r->vkCreateComputePipelines || !r->vkDestroyShaderModule ||
        !r->vkCmdPushConstants || !r->vkCmdFillBuffer || !r->vkCmdUpdateBuffer) return CR_UNSUPPORTED;
    uint32_t count;
    r->vkGetPhysicalDeviceQueueFamilyProperties(r->physicalDevice, &count, NULL);
    if (r->queueFamilyIndex >= count) return CR_UNSUPPORTED;
    VkQueueFamilyProperties *families = SDL_malloc(count * sizeof(*families));
    if (!families) return CR_OUT_OF_MEMORY;
    r->vkGetPhysicalDeviceQueueFamilyProperties(r->physicalDevice, &count, families);
    int supported = r->queueFamilyIndex < count && (families[r->queueFamilyIndex].queueFlags & VK_QUEUE_COMPUTE_BIT);
    SDL_free(families);
    if (!supported) return CR_UNSUPPORTED;

    CR_Context *ctx = SDL_calloc(1, sizeof(*ctx));
    if (!ctx) return CR_OUT_OF_MEMORY;
    ctx->renderer = r;
    CR_Caps *caps = &ctx->caps;
    const VkPhysicalDeviceLimits *limits = &r->physicalDeviceProperties.properties.limits;
    SDL_memcpy(caps->maxGroups, limits->maxComputeWorkGroupCount, sizeof(caps->maxGroups));
    SDL_memcpy(caps->maxLocalSize, limits->maxComputeWorkGroupSize, sizeof(caps->maxLocalSize));
    caps->maxInvocations = limits->maxComputeWorkGroupInvocations;
    caps->maxSharedBytes = limits->maxComputeSharedMemorySize;
    caps->maxPushBytes = limits->maxPushConstantsSize;
    caps->maxSampledImages = SDL_min(SDL_min(limits->maxPerStageDescriptorSamplers, limits->maxDescriptorSetSamplers),
        SDL_min(limits->maxPerStageDescriptorSampledImages, limits->maxDescriptorSetSampledImages));
    caps->maxStorageImages = SDL_min(limits->maxPerStageDescriptorStorageImages, limits->maxDescriptorSetStorageImages);
    caps->maxStorageBuffers = SDL_min(limits->maxPerStageDescriptorStorageBuffers, limits->maxDescriptorSetStorageBuffers);
    caps->maxBufferRange = limits->maxStorageBufferRange;
    caps->bufferAlignment = (uint32_t) limits->minStorageBufferOffsetAlignment;

    for (uint32_t fmt = 0; fmt < SDL_arraysize(ctx->formats); fmt++) {
        VkFormatProperties properties;
        r->vkGetPhysicalDeviceFormatProperties(r->physicalDevice, XNAToVK_SurfaceFormat[fmt], &properties);
        VkFormatFeatureFlags features = properties.optimalTilingFeatures;
        uint32_t usage = 0;
        if (features & VK_FORMAT_FEATURE_SAMPLED_IMAGE_BIT) usage |= CR_IMAGE_SAMPLED;
        if (features & VK_FORMAT_FEATURE_SAMPLED_IMAGE_FILTER_LINEAR_BIT) usage |= CR_IMAGE_LINEAR;
        if (features & VK_FORMAT_FEATURE_COLOR_ATTACHMENT_BIT) usage |= CR_IMAGE_COLOR;
        if (CRVK_Fits(r, fmt, VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, 1, 1))
            usage |= CR_IMAGE_COPY_SRC | CR_IMAGE_COPY_DST;
        /* The pinned logical device does not enable shaderStorageImageExtendedFormats. */
        if ((fmt == FNA3D_SURFACEFORMAT_COLOR || fmt == FNA3D_SURFACEFORMAT_SINGLE ||
             fmt == FNA3D_SURFACEFORMAT_VECTOR4 || fmt == FNA3D_SURFACEFORMAT_HALFVECTOR4 ||
             fmt == FNA3D_SURFACEFORMAT_HDRBLENDABLE) && (features & VK_FORMAT_FEATURE_STORAGE_IMAGE_BIT) &&
            CRVK_Fits(r, fmt, VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_STORAGE_BIT |
                VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, 1, 1))
            usage |= CR_IMAGE_STORAGE;
        ctx->formats[fmt] = usage;
    }
    r->crContext = ctx;
    return CR_OK;
}

FNA3DAPI CR_Result FNA3DCALL CR_GetInterface(FNA3D_Device *device, uint32_t abi,
    uint32_t tableBytes, CR_ComputeAPI *out)
{
    if (!device || !out || tableBytes < sizeof(*out)) return CR_INVALID_ARGUMENT;
    if (abi != CR_COMPUTE_ABI || device->DestroyDevice != VULKAN_DestroyDevice) return CR_UNSUPPORTED;
    VulkanRenderer *r = (VulkanRenderer *) device->driverData;
    if (SDL_ThreadID() != r->crThread) return CR_WRONG_THREAD;
    if (!r->crContext) CR_CHECK(CRVK_Initialize(r));
    CR_ComputeAPI api = {
        .abi = CR_COMPUTE_ABI,
        .size = sizeof(CR_ComputeAPI),
        .context = r->crContext,
        .caps = r->crContext->caps,
        .QueryFormat = CRVK_QueryFormat,
        .SetTargetStorage = CRVK_SetTargetStorage,
        .CreateKernel = CRVK_CreateKernel,
        .CreateImage = CRVK_CreateImage,
        .CreateBuffer = CRVK_CreateBuffer,
        .Release = CRVK_Release,
        .BeginPass = CRVK_BeginPass,
        .BorrowTexture = CRVK_BorrowTexture,
        .BorrowColorTarget = CRVK_BorrowColorTarget,
        .BorrowBackbuffer = CRVK_BorrowBackbuffer,
        .DescribeImage = CRVK_DescribeImage,
        .Dispatch = CRVK_Dispatch,
        .FillBuffer = CRVK_FillBuffer,
        .UploadBuffer = CRVK_UploadBuffer,
        .CopyBuffer = CRVK_CopyBuffer,
        .CopyImage = CRVK_CopyImage,
        .CopyImageToBuffer = CRVK_CopyImageToBuffer,
        .EndPass = CRVK_EndPass,
        .Submit = CRVK_Submit,
        .Poll = CRVK_Poll,
        .Wait = CRVK_Wait,
        .MapReadback = CRVK_MapReadback,
        .UnmapReadback = CRVK_UnmapReadback
    };
#ifdef CR_CAPTURE_LIBRARY
    if (CR_Tracing()) CR_Instrument(&api);
#endif
    *out = api;
    return CR_OK;
}
