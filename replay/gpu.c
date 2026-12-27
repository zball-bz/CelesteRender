#include "replay.h"

#include <stdio.h>

/* Recorded IDs are logical object names. The player may allocate resources
 * in a different order and is never allowed to cast a recorded value. */
static CR_Handle lookup(const CR_Replay *run, CR_Handle id)
{
    Uint32 slot = (Uint32) id - 1;
    if (slot >= run->idCount || run->ids[slot].recorded != id) return 0;
    return run->ids[slot].live;
}

static CR_Result remember(CR_Replay *run, CR_Handle id, CR_Handle live)
{
    Uint32 slot = (Uint32) id - 1;
    /* Creation/borrow ops introduce slots in order, or reuse old ones. */
    if (slot > run->idCount) return CR_INVALID_HANDLE;
    if (slot == run->idCount) {
        CR_Id *ids = SDL_realloc(run->ids, ((size_t) slot + 1) * sizeof(*ids));
        if (!ids) return CR_OUT_OF_MEMORY;
        run->ids = ids;
        run->idCount++;
    }
    run->ids[slot].recorded = id;
    run->ids[slot].live = live;
    return CR_OK;
}

static CR_Result execute(CR_Replay *run, const CR_GpuRecord *r, const Uint8 *data,
    FNA3D_Texture **textures, Uint64 textureCount)
{
    CR_ComputeAPI *api = &run->gpu;
    CR_Context *ctx = api->context;
    CR_Handle id = lookup(run, r->id);
    CR_Handle result = 0;
    CR_Result status;
    if (r->bytes && r->op != GPU_KERNEL && r->op != GPU_BEGIN && r->op != GPU_DISPATCH &&
        r->op != GPU_UPLOAD) return CR_INVALID_ARGUMENT;
    switch (r->op) {
    case GPU_TARGET_STORAGE:
        return api->SetTargetStorage(ctx, r->args.storage.format, r->args.storage.enable);
    case GPU_KERNEL: {
        Uint32 n = r->args.kernel.bindingCount;
        Uint32 bytes = r->args.kernel.codeBytes;
        if (!bytes || bytes % 4 || n > CR_MAX_BINDINGS ||
            (Uint64) bytes + n * sizeof(CR_Layout) >= r->bytes || data[r->bytes - 1]) return CR_INVALID_ARGUMENT;
        const CR_Layout *layout = (const CR_Layout *) (data + bytes);
        const char *entry = (const char *) (layout + n);
        CR_KernelDesc kernel = {(const Uint32 *) data, bytes, entry, layout, n, r->args.kernel.pushBytes};
        status = api->CreateKernel(ctx, &kernel, &result);
        break;
    }
    case GPU_IMAGE:
        status = api->CreateImage(ctx, r->args.image.format, r->args.image.width, r->args.image.height, &result);
        break;
    case GPU_BUFFER:
        status = api->CreateBuffer(ctx, r->args.buffer.type, r->args.buffer.bytes, &result);
        break;
    case GPU_RELEASE:
        return api->Release(ctx, id);
    case GPU_BEGIN:
        if (!r->bytes || data[r->bytes - 1]) return CR_INVALID_ARGUMENT;
        return api->BeginPass(ctx, (const char *) data);
    case GPU_TEXTURE:
        if (r->args.textureIndex >= textureCount || !textures[r->args.textureIndex]) return CR_INVALID_HANDLE;
        status = api->BorrowTexture(ctx, textures[r->args.textureIndex], &result);
        break;
    case GPU_TARGET:
        status = api->BorrowColorTarget(ctx, r->args.slot, &result);
        break;
    case GPU_BACKBUFFER:
        status = api->BorrowBackbuffer(ctx, &result);
        break;
    case GPU_DISPATCH: {
        Uint32 n = r->args.dispatch.bindingCount;
        Uint32 push = r->args.dispatch.pushBytes;
        if (n > CR_MAX_BINDINGS || (Uint64) n * sizeof(CR_Binding) + push != r->bytes)
            return CR_INVALID_ARGUMENT;
        CR_Binding bindings[CR_MAX_BINDINGS];
        if (n) SDL_memcpy(bindings, data, n * sizeof(*bindings));
        for (Uint32 i = 0; i < n; i++) bindings[i].resource = lookup(run, bindings[i].resource);
        CR_Dispatch dispatch = {id, {0}, n, bindings, push ? data + n * sizeof(*bindings) : NULL, push};
        SDL_memcpy(dispatch.groups, r->args.dispatch.groups, sizeof(dispatch.groups));
        status = api->Dispatch(ctx, &dispatch);
        if (status == CR_OK) run->recordedDispatches++;
        return status;
    }
    case GPU_FILL:
        return api->FillBuffer(ctx, id, r->args.write.offset, r->args.write.bytes, r->args.write.value);
    case GPU_UPLOAD:
        return api->UploadBuffer(ctx, id, r->args.write.offset, r->bytes, data);
    case GPU_COPY_BUFFER:
        return api->CopyBuffer(ctx, lookup(run, r->args.copy.src), r->args.copy.srcOffset, id,
            r->args.copy.dstOffset, r->args.copy.bytes);
    case GPU_COPY_IMAGE:
        return api->CopyImage(ctx, lookup(run, r->args.copy.src), id);
    case GPU_IMAGE_TO_BUFFER:
        return api->CopyImageToBuffer(ctx, lookup(run, r->args.copy.src), id, r->args.copy.dstOffset);
    case GPU_END:
        return api->EndPass(ctx);
    case GPU_SUBMIT:
        status = api->Submit(ctx, &result);
        break;
    default:
        return CR_UNSUPPORTED;
    }
    return status == CR_OK ? remember(run, r->id, result) : status;
}

int CR_PlayCompute(CR_Replay *run, FNA3D_Device *device, Uint64 command, const CR_GpuRecord *r,
    const Uint8 *data, FNA3D_Texture **textures, Uint64 textureCount)
{
    if (run->executedOps >= run->gpuOps) return 0;
    if (!run->gpu.context &&
        CR_GetInterface(device, CR_COMPUTE_ABI, sizeof(run->gpu), &run->gpu) != CR_OK) {
        fprintf(stderr, "This recording requires the Vulkan compute extension\n");
        return 0;
    }
    CR_Result status = execute(run, r, data, textures, textureCount);
    if (status != CR_OK) {
        fprintf(stderr, "Compute op %u at command %llu failed (CR_Result %d)\n",
            r->op, (unsigned long long) command, status);
        return 0;
    }
    run->executedOps++;
    if (r->op == GPU_BEGIN)
        return CR_EndPass(run->passes, device, command, CR_GPU_BEGIN, (const char *) data);
    if (r->op == GPU_END) {
        CR_ComputeOutputs(run->passes, r->args.end.mask, r->args.end.dispatches);
        return CR_EndPass(run->passes, device, command, CR_GPU_END, NULL);
    }
    return 1;
}
