/* Intercept successful mutating calls only in an active trace. This layer
 * sits above the backend: nested helper calls are not recorded twice. */
#include "gpu.h"

static void CR_RecordOp(CR_Context *c, CR_GpuRecord *op)
{
    CR_TraceGPU(c->renderer->parentDevice, op, NULL, NULL);
}

static void CR_WroteImage(CR_Context *c, CR_Handle id)
{
    VulkanTexture *t = CRVK_Image(c, id);
    VulkanRenderer *r = c->renderer;
    for (int32_t i = 0; i < r->nextRenderPassColorAttachmentCount; i++) {
        if (t == r->nextRenderPassColorAttachments[i]) c->writtenTargets |= 1u << i;
    }
}

static CR_Result FNA3DCALL CR_RecordStorage(CR_Context *c, uint32_t fmt, uint32_t enable)
{
    CR_CHECK(CRVK_SetTargetStorage(c, fmt, enable));
    CR_GpuRecord op = {GPU_TARGET_STORAGE};
    op.args.storage.format = fmt;
    op.args.storage.enable = enable;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordKernel(CR_Context *c, const CR_KernelDesc *desc, CR_Handle *id)
{
    CR_CHECK(CRVK_CreateKernel(c, desc, id));
    CR_GpuRecord op = {GPU_KERNEL, 0, *id};
    op.args.kernel.codeBytes = desc->codeBytes;
    op.args.kernel.bindingCount = desc->bindingCount;
    op.args.kernel.pushBytes = desc->pushBytes;
    CR_Payload parts[3] = {{desc->spirv, desc->codeBytes},
        {desc->layout, desc->bindingCount * (uint32_t) sizeof(CR_Layout)},
        {desc->entry, (uint32_t) SDL_strlen(desc->entry) + 1}};
    CR_TraceGPU(c->renderer->parentDevice, &op, NULL, parts);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordImage(CR_Context *c, uint32_t fmt, uint32_t w, uint32_t h, CR_Handle *id)
{
    CR_CHECK(CRVK_CreateImage(c, fmt, w, h, id));
    CR_GpuRecord op = {GPU_IMAGE, 0, *id};
    op.args.image.format = fmt;
    op.args.image.width = w;
    op.args.image.height = h;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordBuffer(CR_Context *c, uint32_t type, uint32_t bytes, CR_Handle *id)
{
    CR_CHECK(CRVK_CreateBuffer(c, type, bytes, id));
    CR_GpuRecord op = {GPU_BUFFER, 0, *id};
    op.args.buffer.type = type;
    op.args.buffer.bytes = bytes;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordRelease(CR_Context *c, CR_Handle id)
{
    CR_CHECK(CRVK_Release(c, id));
    CR_GpuRecord op = {GPU_RELEASE, 0, id};
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordBegin(CR_Context *c, const char *name)
{
    CR_CHECK(CRVK_BeginPass(c, name));
    c->writtenTargets = c->dispatches = 0;
    CR_GpuRecord op = {GPU_BEGIN};
    CR_Payload parts[3] = {{name, (uint32_t) SDL_strlen(name) + 1}};
    CR_TraceGPU(c->renderer->parentDevice, &op, NULL, parts);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordTexture(CR_Context *c, FNA3D_Texture *texture, CR_Handle *id)
{
    CR_CHECK(CRVK_BorrowTexture(c, texture, id));
    CR_GpuRecord op = {GPU_TEXTURE, 0, *id};
    CR_TraceGPU(c->renderer->parentDevice, &op, texture, NULL);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordTarget(CR_Context *c, uint32_t slot, CR_Handle *id)
{
    CR_CHECK(CRVK_BorrowColorTarget(c, slot, id));
    CR_GpuRecord op = {GPU_TARGET, 0, *id};
    op.args.slot = slot;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordBackbuffer(CR_Context *c, CR_Handle *id)
{
    CR_CHECK(CRVK_BorrowBackbuffer(c, id));
    CR_GpuRecord op = {GPU_BACKBUFFER, 0, *id};
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordDispatch(CR_Context *c, const CR_Dispatch *dispatch)
{
    CR_CHECK(CRVK_Dispatch(c, dispatch));
    CR_Kernel *kernel = &CRVK_Get(c, dispatch->kernel)->data.kernel;
    c->dispatches++;
    for (uint32_t i = 0; i < kernel->count; ++i) {
        uint32_t kind = kernel->bindings[i].kind;
        if (kind == CR_STORAGE_IMAGE_WRITE || kind == CR_STORAGE_IMAGE_RW)
            CR_WroteImage(c, dispatch->bindings[i].resource);
    }
    CR_GpuRecord op = {GPU_DISPATCH, 0, dispatch->kernel};
    SDL_memcpy(op.args.dispatch.groups, dispatch->groups, sizeof(dispatch->groups));
    op.args.dispatch.bindingCount = dispatch->bindingCount;
    op.args.dispatch.pushBytes = dispatch->pushBytes;
    CR_Payload parts[3] = {{dispatch->bindings, dispatch->bindingCount * (uint32_t) sizeof(CR_Binding)},
        {dispatch->pushData, dispatch->pushBytes}};
    CR_TraceGPU(c->renderer->parentDevice, &op, NULL, parts);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordFill(CR_Context *c, CR_Handle id, uint32_t offset, uint32_t bytes, uint32_t value)
{
    CR_CHECK(CRVK_FillBuffer(c, id, offset, bytes, value));
    CR_GpuRecord op = {GPU_FILL, 0, id};
    op.args.write.offset = offset;
    op.args.write.bytes = bytes;
    op.args.write.value = value;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordUpload(CR_Context *c, CR_Handle id, uint32_t offset, uint32_t bytes, const void *data)
{
    CR_CHECK(CRVK_UploadBuffer(c, id, offset, bytes, data));
    CR_GpuRecord op = {GPU_UPLOAD, 0, id};
    op.args.write.offset = offset;
    CR_Payload parts[3] = {{data, bytes}};
    CR_TraceGPU(c->renderer->parentDevice, &op, NULL, parts);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordBufferCopy(CR_Context *c, CR_Handle src, uint32_t srcOffset,
    CR_Handle dst, uint32_t dstOffset, uint32_t bytes)
{
    CR_CHECK(CRVK_CopyBuffer(c, src, srcOffset, dst, dstOffset, bytes));
    CR_GpuRecord op = {GPU_COPY_BUFFER, 0, dst};
    op.args.copy.src = src;
    op.args.copy.srcOffset = srcOffset;
    op.args.copy.dstOffset = dstOffset;
    op.args.copy.bytes = bytes;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordImageCopy(CR_Context *c, CR_Handle src, CR_Handle dst)
{
    CR_CHECK(CRVK_CopyImage(c, src, dst));
    CR_WroteImage(c, dst);
    CR_GpuRecord op = {GPU_COPY_IMAGE, 0, dst};
    op.args.copy.src = src;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordImageToBuffer(CR_Context *c, CR_Handle src, CR_Handle dst, uint32_t offset)
{
    CR_CHECK(CRVK_CopyImageToBuffer(c, src, dst, offset));
    CR_GpuRecord op = {GPU_IMAGE_TO_BUFFER, 0, dst};
    op.args.copy.src = src;
    op.args.copy.dstOffset = offset;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordEnd(CR_Context *c)
{
    CR_CHECK(CRVK_EndPass(c));
    CR_GpuRecord op = {GPU_END};
    op.args.end.mask = c->writtenTargets;
    op.args.end.dispatches = c->dispatches;
    CR_RecordOp(c, &op);
    return CR_OK;
}

static CR_Result FNA3DCALL CR_RecordSubmit(CR_Context *c, CR_Handle *ticket)
{
    CR_CHECK(CRVK_Submit(c, ticket));
    CR_GpuRecord op = {GPU_SUBMIT, 0, *ticket};
    CR_RecordOp(c, &op);
    return CR_OK;
}

static void CR_Instrument(CR_ComputeAPI *api)
{
    api->SetTargetStorage = CR_RecordStorage;
    api->CreateKernel = CR_RecordKernel;
    api->CreateImage = CR_RecordImage;
    api->CreateBuffer = CR_RecordBuffer;
    api->Release = CR_RecordRelease;
    api->BeginPass = CR_RecordBegin;
    api->BorrowTexture = CR_RecordTexture;
    api->BorrowColorTarget = CR_RecordTarget;
    api->BorrowBackbuffer = CR_RecordBackbuffer;
    api->Dispatch = CR_RecordDispatch;
    api->FillBuffer = CR_RecordFill;
    api->UploadBuffer = CR_RecordUpload;
    api->CopyBuffer = CR_RecordBufferCopy;
    api->CopyImage = CR_RecordImageCopy;
    api->CopyImageToBuffer = CR_RecordImageToBuffer;
    api->EndPass = CR_RecordEnd;
    api->Submit = CR_RecordSubmit;
}
