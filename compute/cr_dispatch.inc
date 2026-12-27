/* ABI 1: one descriptor set, explicit binding numbers, no descriptor arrays.
 * Kernels are trusted application assets. This checks the compute entry point
 * and device limits, not full SPIR-V validity; validate modules at build time. */
static CR_Result CRVK_CheckCode(const CR_Context *ctx, const CR_KernelDesc *desc)
{
    const uint32_t *code = desc->spirv;
    uint32_t words = desc->codeBytes / 4;
    if (!code || (uintptr_t) code % 4 || words < 5 || desc->codeBytes % 4 ||
        code[0] != 0x07230203u || !desc->entry || !*desc->entry) return CR_INVALID_ARGUMENT;
    if (code[1] != 0x00010000u) return CR_UNSUPPORTED;
    uint32_t entry = 0;
    for (uint32_t i = 5; i < words;) {
        uint32_t n = code[i] >> 16;
        uint32_t op = code[i] & 65535u;
        if (!n || n > words - i) return CR_INVALID_ARGUMENT;
        if (op == 15 && n >= 4 && code[i + 1] == 5) { /* OpEntryPoint GLCompute */
            const char *name = (const char *) (code + i + 3);
            if (!memchr(name, 0, (n - 3) * 4)) return CR_INVALID_ARGUMENT;
            if (!SDL_strcmp(name, desc->entry)) entry = code[i + 2];
        }
        if (op == 16 && n == 6 && entry && code[i + 1] == entry && code[i + 2] == 17) {
            /* OpExecutionMode LocalSize. Specialization of local size is not part of v1. */
            uint64_t threads = 1;
            for (uint32_t axis = 0; axis < 3; axis++) {
                uint32_t size = code[i + 3 + axis];
                if (!size || size > ctx->caps.maxLocalSize[axis]) return CR_UNSUPPORTED;
                threads *= size;
                if (threads > ctx->caps.maxInvocations) return CR_UNSUPPORTED;
            }
            return CR_OK;
        }
        i += n;
    }
    return entry ? CR_UNSUPPORTED : CR_INVALID_ARGUMENT;
}

static VkDescriptorType CRVK_DescriptorType(uint32_t kind)
{
    if (kind <= CR_SAMPLE_LINEAR) return VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    if (kind <= CR_STORAGE_IMAGE_RW) return VK_DESCRIPTOR_TYPE_STORAGE_IMAGE;
    return VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
}

static CR_Result CRVK_Layout(CR_Context *ctx, const CR_KernelDesc *desc, VkDescriptorSetLayoutBinding *bindings)
{
    if ((desc->bindingCount && !desc->layout) || desc->bindingCount > CR_MAX_BINDINGS ||
        desc->pushBytes % 4 || desc->pushBytes > ctx->caps.maxPushBytes) return CR_INVALID_ARGUMENT;
    uint32_t sampled = 0, storage = 0, buffers = 0;
    for (uint32_t i = 0; i < desc->bindingCount; i++) {
        const CR_Layout *b = desc->layout + i;
        if (b->kind < CR_SAMPLE_POINT || b->kind > CR_STORAGE_BUFFER_RW) return CR_INVALID_ARGUMENT;
        for (uint32_t j = 0; j < i; j++) {
            if (desc->layout[j].binding == b->binding) return CR_INVALID_ARGUMENT;
        }
        if (b->kind >= CR_STORAGE_BUFFER_READ) {
            if (b->format) return CR_INVALID_ARGUMENT;
            buffers++;
        } else {
            uint32_t flags;
            CR_CHECK(CRVK_QueryFormat(ctx, b->format, &flags));
            if (b->kind <= CR_SAMPLE_LINEAR) {
                if (!(flags & CR_IMAGE_SAMPLED) || (b->kind == CR_SAMPLE_LINEAR && !(flags & CR_IMAGE_LINEAR)))
                    return CR_UNSUPPORTED;
                sampled++;
            } else {
                if (!(flags & CR_IMAGE_STORAGE)) return CR_UNSUPPORTED;
                storage++;
            }
        }
        bindings[i].binding = b->binding;
        bindings[i].descriptorType = CRVK_DescriptorType(b->kind);
        bindings[i].descriptorCount = 1;
        bindings[i].stageFlags = VK_SHADER_STAGE_COMPUTE_BIT;
    }
    if (sampled > ctx->caps.maxSampledImages || storage > ctx->caps.maxStorageImages ||
        buffers > ctx->caps.maxStorageBuffers) return CR_UNSUPPORTED;
    return CR_OK;
}

static VkResult CRVK_BuildPipeline(VulkanRenderer *r, const CR_KernelDesc *desc,
    const VkDescriptorSetLayoutBinding *bindings, CR_Kernel *kernel)
{
    VkDescriptorSetLayoutCreateInfo set = {VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    set.bindingCount = desc->bindingCount;
    set.pBindings = bindings;
    VkResult status = r->vkCreateDescriptorSetLayout(r->logicalDevice, &set, NULL, &kernel->setLayout);
    if (status != VK_SUCCESS) return status;
    VkPushConstantRange range = {VK_SHADER_STAGE_COMPUTE_BIT, 0, desc->pushBytes};
    VkPipelineLayoutCreateInfo layout = {VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    layout.setLayoutCount = 1;
    layout.pSetLayouts = &kernel->setLayout;
    layout.pushConstantRangeCount = desc->pushBytes ? 1 : 0;
    layout.pPushConstantRanges = &range;
    status = r->vkCreatePipelineLayout(r->logicalDevice, &layout, NULL, &kernel->layout);
    if (status != VK_SUCCESS) return status;
    VkShaderModuleCreateInfo code = {VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    code.codeSize = desc->codeBytes;
    code.pCode = desc->spirv;
    VkShaderModule module;
    status = r->vkCreateShaderModule(r->logicalDevice, &code, NULL, &module);
    if (status != VK_SUCCESS) return status;
    VkComputePipelineCreateInfo pipeline = {VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
    pipeline.stage.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
    pipeline.stage.stage = VK_SHADER_STAGE_COMPUTE_BIT;
    pipeline.stage.module = module;
    pipeline.stage.pName = desc->entry;
    pipeline.layout = kernel->layout;
    status = r->vkCreateComputePipelines(r->logicalDevice, r->pipelineCache, 1, &pipeline, NULL, &kernel->pipeline);
    r->vkDestroyShaderModule(r->logicalDevice, module, NULL);
    return status;
}

static CR_Result FNA3DCALL CRVK_CreateKernel(CR_Context *ctx, const CR_KernelDesc *desc, CR_Handle *kernel)
{
    CR_CHECK(CRVK_Check(ctx));
    if (!desc || !kernel) return CR_INVALID_ARGUMENT;
    CR_CHECK(CRVK_CheckCode(ctx, desc));
    VkDescriptorSetLayoutBinding bindings[CR_MAX_BINDINGS] = {0};
    CR_CHECK(CRVK_Layout(ctx, desc, bindings));
    CR_Object *o = CRVK_New(ctx, CR_KERNEL);
    if (!o) return CR_OUT_OF_MEMORY;
    CR_Kernel *k = &o->data.kernel;
    VkResult status = CRVK_BuildPipeline(ctx->renderer, desc, bindings, k);
    if (status != VK_SUCCESS) {
        CRVK_DestroyKernel(ctx->renderer, k);
        CRVK_Drop(ctx, o);
        return CRVK_Result(status);
    }
    k->count = desc->bindingCount;
    k->pushBytes = desc->pushBytes;
    if (k->count) SDL_memcpy(k->bindings, desc->layout, k->count * sizeof(CR_Layout));
    *kernel = o->id;
    return CR_OK;
}

/* Ring storage is tied to FNA command buffers, not the number of Presents.
 * Allocate a new descriptor set per dispatch, never mutate an in-flight set. */
static VkResult CRVK_AllocateSet(VulkanRenderer *r, VulkanCommandBuffer *cb, VkDescriptorSetLayout layout,
    VkDescriptorSet *out)
{
    enum { SETS = 32, DESCRIPTORS = SETS * CR_MAX_BINDINGS };
    CR_Pool *pool = cb->crPools;
    while (pool && pool->used == SETS) pool = pool->next;
    if (!pool) {
        VkDescriptorPoolSize sizes[] = {
            {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, DESCRIPTORS},
            {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, DESCRIPTORS},
            {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, DESCRIPTORS}
        };
        VkDescriptorPoolCreateInfo info = {VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
        info.maxSets = SETS;
        info.poolSizeCount = SDL_arraysize(sizes);
        info.pPoolSizes = sizes;
        pool = SDL_calloc(1, sizeof(*pool));
        if (!pool) return VK_ERROR_OUT_OF_HOST_MEMORY;
        VkResult status = r->vkCreateDescriptorPool(r->logicalDevice, &info, NULL, &pool->pool);
        if (status != VK_SUCCESS) {
            SDL_free(pool);
            return status;
        }
        pool->next = cb->crPools;
        cb->crPools = pool;
    }
    VkDescriptorSetAllocateInfo alloc = {VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
    alloc.descriptorPool = pool->pool;
    alloc.descriptorSetCount = 1;
    alloc.pSetLayouts = &layout;
    VkResult result = r->vkAllocateDescriptorSets(r->logicalDevice, &alloc, out);
    if (result == VK_SUCCESS) pool->used++;
    return result;
}

static CR_Result CRVK_CheckBindings(CR_Context *ctx, const CR_Kernel *k, const CR_Dispatch *dispatch,
    CR_Object **resources)
{
    if (dispatch->bindingCount != k->count || (k->count && !dispatch->bindings) ||
        dispatch->pushBytes != k->pushBytes || (k->pushBytes && !dispatch->pushData)) return CR_INVALID_ARGUMENT;
    for (uint32_t axis = 0; axis < 3; axis++) {
        if (!dispatch->groups[axis] || dispatch->groups[axis] > ctx->caps.maxGroups[axis]) return CR_INVALID_ARGUMENT;
    }
    for (uint32_t i = 0; i < k->count; i++) {
        const CR_Binding *b = dispatch->bindings + i;
        const CR_Layout *layout = k->bindings + i;
        CR_Object *o = CRVK_Get(ctx, b->resource);
        if (!o) return CR_INVALID_HANDLE;
        if (layout->kind >= CR_STORAGE_BUFFER_READ) {
            CR_CHECK(CRVK_Range(o, b->offset, b->bytes, 0));
            if (b->offset % ctx->caps.bufferAlignment || b->bytes > ctx->caps.maxBufferRange)
                return CR_INVALID_ARGUMENT;
        } else {
            CR_ImageInfo info;
            CR_CHECK(CRVK_DescribeImage(ctx, b->resource, &info));
            if (b->bytes || b->offset || info.format != layout->format) return CR_INVALID_ARGUMENT;
            uint32_t needed = layout->kind <= CR_SAMPLE_LINEAR ? CR_IMAGE_SAMPLED : CR_IMAGE_STORAGE;
            if (!(info.usage & needed)) return CR_UNSUPPORTED;
            if (layout->kind != CR_STORAGE_IMAGE_WRITE && o->data.image->resourceAccessType == RESOURCE_ACCESS_NONE)
                return CR_INVALID_STATE;
        }
        /* No implicit sampled/storage feedback. To update in place, declare
         * a single RW binding and synchronize inside the kernel as needed. */
        for (uint32_t j = 0; j < i; j++) {
            if (resources[j] != o) continue;
            if (layout->kind <= CR_SAMPLE_LINEAR && k->bindings[j].kind <= CR_SAMPLE_LINEAR) continue;
            if (o->type == CR_BUFFER) {
                const CR_Binding *prev = dispatch->bindings + j;
                if (b->offset >= prev->offset + prev->bytes || prev->offset >= b->offset + b->bytes) continue;
            }
            return CR_INVALID_ARGUMENT;
        }
        resources[i] = o;
    }
    return CR_OK;
}

static CR_Result FNA3DCALL CRVK_Dispatch(CR_Context *ctx, const CR_Dispatch *dispatch)
{
    CR_CHECK(CRVK_InPass(ctx));
    if (!dispatch) return CR_INVALID_ARGUMENT;
    CR_Object *o = CRVK_Get(ctx, dispatch->kernel);
    if (!o || o->type != CR_KERNEL) return CR_INVALID_HANDLE;
    CR_Kernel *k = &o->data.kernel;
    CR_Object *resources[CR_MAX_BINDINGS];
    CR_CHECK(CRVK_CheckBindings(ctx, k, dispatch, resources));
    VulkanRenderer *r = ctx->renderer;
    VkDescriptorImageInfo images[CR_MAX_BINDINGS] = {0};
    VkDescriptorBufferInfo buffers[CR_MAX_BINDINGS] = {0};
    VkWriteDescriptorSet writes[CR_MAX_BINDINGS] = {0};
    CRVK_Lock(r);
    VulkanCommandBuffer *cb = CRVK_Current(r);
    VkDescriptorSet set;
    VkResult status = CRVK_AllocateSet(r, cb, k->setLayout, &set);
    if (status != VK_SUCCESS) {
        CRVK_Unlock(r);
        return CRVK_Result(status);
    }
    for (uint32_t i = 0; i < k->count; i++) {
        const CR_Binding *binding = &dispatch->bindings[i];
        uint32_t kind = k->bindings[i].kind;
        writes[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        writes[i].dstSet = set;
        writes[i].dstBinding = k->bindings[i].binding;
        writes[i].descriptorCount = 1;
        writes[i].descriptorType = CRVK_DescriptorType(kind);
        if (kind >= CR_STORAGE_BUFFER_READ) {
            VulkanBuffer *b = resources[i]->data.buffer;
            CRVK_BufferBarrier(r, b, RESOURCE_ACCESS_COMPUTE_STORAGE);
            buffers[i].buffer = b->buffer;
            buffers[i].offset = binding->offset;
            buffers[i].range = binding->bytes;
            writes[i].pBufferInfo = &buffers[i];
        } else {
            VulkanTexture *t = resources[i]->data.image;
            if (kind <= CR_SAMPLE_LINEAR) {
                FNA3D_SamplerState sampler = {0};
                sampler.filter = kind == CR_SAMPLE_LINEAR ? FNA3D_TEXTUREFILTER_LINEAR : FNA3D_TEXTUREFILTER_POINT;
                sampler.addressU = sampler.addressV = sampler.addressW = FNA3D_TEXTUREADDRESSMODE_CLAMP;
                images[i].sampler = VULKAN_INTERNAL_FetchSamplerState(r, &sampler, 1);
                if (!images[i].sampler) {
                    CRVK_Unlock(r);
                    return CR_DRIVER_ERROR;
                }
                CRVK_ImageBarrier(r, t, RESOURCE_ACCESS_ANY_SHADER_READ_SAMPLED_IMAGE);
                images[i].imageView = t->view;
            } else {
                CRVK_ImageBarrier(r, t, RESOURCE_ACCESS_COMPUTE_STORAGE);
                images[i].imageView = t->isRenderTarget ? t->rtViews[0] : t->view;
            }
            images[i].imageLayout = AccessMap[t->resourceAccessType].imageLayout;
            writes[i].pImageInfo = &images[i];
        }
    }
    r->vkUpdateDescriptorSets(r->logicalDevice, k->count, writes, 0, NULL);
    r->vkCmdBindPipeline(cb->commandBuffer, VK_PIPELINE_BIND_POINT_COMPUTE, k->pipeline);
    r->vkCmdBindDescriptorSets(cb->commandBuffer, VK_PIPELINE_BIND_POINT_COMPUTE, k->layout, 0, 1, &set, 0, NULL);
    if (k->pushBytes) r->vkCmdPushConstants(cb->commandBuffer, k->layout, VK_SHADER_STAGE_COMPUTE_BIT,
        0, k->pushBytes, dispatch->pushData);
    r->vkCmdDispatch(cb->commandBuffer, dispatch->groups[0], dispatch->groups[1], dispatch->groups[2]);
    CRVK_Unlock(r);
    return CR_OK;
}
