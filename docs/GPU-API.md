# GPU extension for GI and recording (proposal)

**Decision:** add a versioned, optional C extension to the FNA3D build. The
renderer owns command recording, queue submission and resource state. A mod
describes *what* to run at a known point in the game. It never borrows a
command buffer, submits work behind FNA3D's back or tries to infer game
semantics from Vulkan calls. Keep the existing FNA ABI and stock Everest.

This document describes the target design, not a list of current exports.
[Compute ABI 1](COMPUTE.md) implements the first subset on the pinned Vulkan
driver, including pass-scoped borrows, storage, dispatch and asynchronous
readback. The [pass verifier](PASS-REPLAY.md) handles both graphics and
native compute recordings.

## What is missing?

In the [pinned API](https://github.com/zball-bz/FNA3D/blob/2a6f8586c8d032da18f707eb340bfbef26d1ff8b/include/FNA3D.h), keep the graphics
pipeline, effects, geometry uploads, render targets and presentation.
[SysRenderer](https://github.com/zball-bz/FNA3D/blob/2a6f8586c8d032da18f707eb340bfbef26d1ff8b/include/FNA3D_SysRenderer.h) returns the Vulkan
instance, physical/logical device and queue family. It does **not** identify
the current image version, command position, hazards, or completion of a
frame. In [the driver](https://github.com/zball-bz/FNA3D/blob/2a6f8586c8d032da18f707eb340bfbef26d1ff8b/src/FNA3D_Driver_Vulkan.c#L10054),
`VULKAN_CreateSysTexture` wraps an external image/view with incomplete
dimensions and state. It is not an export of a live FNA texture.
`VULKAN_CreateTexture2D` does not request storage usage. Queue selection
prefers, but does not require, compute. A native device pointer alone solves
none of these problems.

| Consumer / call site | Data and ordering required | Additional facility |
| --- | --- | --- |
| CelesteGI: `GIPipeline.OnDistortRender` | Gameplay albedo and the **pre-distortion** Level background, then replace gameplay before vanilla distortion | Borrow named FNA textures, copy when read/write would alias, publish result to FNA |
| `GIRenderer.BuildLayers`, `Reduce`, `BuildMedium` | RGBA8 channel masks; two independent reductions down to 1×1; RGBA16F including alpha; water heights in a width × 4 R32F upload | Format/usage queries, point/linear sampling, storage images, constants, upload |
| `Trace`, `TraceAttachedLight`, `Scatter`, `Composite`, `OnGlitchApply` | Additive draws on one target, ping-pong illumination, at least six sampled inputs in the existing path, later bloom/reflection | Ordered compute between graphics passes, persistent images, declared read/write dependencies. Keep blending in graphics where cheaper |
| CelesteRec: `RenderCapture`, `RecorderSession.OnEngineRenderCore` | Color-graded 320×180 world + full-resolution premultiplied HUD **or** exact flattened output (zoom, wipes, non-separable blends) | Semantic taps, output rectangle/orientation and color metadata, frame ID independent of display |
| `native/src/gpu/gpu_frontend.cpp`: Pack → Search → CPU | Clear uint counter/map; compact nonuniform cells with atomics; read previous grid, write hints; read map and variable-length detail asynchronously | Byte-range storage buffers, fill/copy, dispatch, staging slots, completion without Present |
| Expand / `d3d11_p010_converter.cpp` | Optional reconstruction of a retained slot or direct composition to limited-range BT.709 P010 | Separate Y and UV storage planes or packed buffers; optional negotiated external encoder handoff |

## Minimal contract

Names below are provisional. One optional symbol
`CR_GetInterface(device, abiMajor, tableBytes, outTable)` returns status and
a size-tagged function table. Resolve dynamically; missing symbol, wrong
major, unsupported driver or missing required features leave the mod on its
existing path. Append fields only; use fixed-width scalars and opaque
device-scoped (slot, generation) handles. No C++ objects, managed pointers
held after a call, or Vulkan types in the core ABI.

| Group | Operations and contract |
| --- | --- |
| Discovery | `GetCaps`, `QueryFormat(format, usages)`: enabled features **on this device/queue**, workgroup size/count/shared memory, descriptor counts, buffer size/alignment, push-constant bound, typed storage/sampling/linear filtering, transfer and export capabilities. Report unsupported combinations, not just the GPU model. |
| Frame and interop | `BeginFrame(frameId, tick, pts, timebase)`, `BorrowTexture(fnaTexture)`, `BorrowColorTarget(slot)`, `BorrowBackbuffer()`, `Describe(image)`, `Tag(semantic, view, metadata)`, `EndFrame()`. A view specifies mip/layer, region, dimensions, samples, format, origin, color transfer/range and alpha convention. Return the resolved pre-present image, not an arbitrary swapchain image. |
| Resources | `CreateImage(desc)`, `CreateBuffer(size, usage)`, `CreateSampler(desc)`, `Release(handle)`. Usages include Sample, StorageRead/Write, Color, TransferSrc/Dst, Upload/Readback. Use separate scratch images for incompatible usages. Reuse FNA uploads or `Upload(range, bytes)`; copy data before return. |
| Compute | `CreateKernel(spirv, entry, bindingLayout, specialization)`, `BeginPass(label)`, `Dispatch(kernel, groupsXYZ, bindings[], constants)`, `EndPass()`. Each binding has set/binding, kind, typed view or offset/length and access. Constants are copied; use uniform/storage buffers for larger arrays. Dispatch **groups**, not pixels. Record dependencies at every dispatch even inside one logical pass. |
| Transfer | `FillBuffer(range, u32)`, `CopyBuffer(srcRange, dst)`, `CopyImage(srcView, dstView)`, `Resolve(view)`, `RequestReadback(ranges)`. Specify valid row bytes, row pitch and offsets. No implicit scale, gamma conversion, premultiplication or CPU stall. Composite/scale in an explicit pass. |
| Submission | `Submit() → ticket`, `Poll(ticket)`, `Wait(ticket, timeout)`, `MapReadback(request) → spans`, `Unmap`, `ReleaseTicket`. A ticket covers the recorded prefix, never an unsubmitted future Present. Map only after completion; return NotReady, Timeout, DeviceLost or InvalidHandle distinctly. |
| Diagnostics | Names and stable call-order IDs, `Checkpoint(outputs[], policy)` and optional timestamp queries. The same descriptions drive barriers, capture and replay. Debug readbacks are **not** the recording fast path. |

**Ownership.** Record on FNA's render thread after flushing pending
SpriteBatch draws. The game owns its textures. A borrow expires at the end
of the frame or earlier on disposal/recreation/reset; internal references
keep already recorded work alive. Never retain a borrowed handle as history.
Copy required history to owned resources. Retire owned objects, descriptors,
uploads and readback slots only after their last GPU **and** CPU/encoder use.
On reset, invalidate image generations, re-query capabilities and cut history;
on device loss fail pending tickets, do not reuse their memory as good data.

**Semantics live above the driver.** A thin Everest adapter knows
`Gameplay`, `BackgroundBeforeDistort`, `GradedWorld`, `Hud` and
`FinalColor`. It provides camera delta, cut/zoom/wipe flags, viewport and
source-to-output transform. FNA3D cannot reconstruct hidden layers from a
flat image. If a separate HUD cannot be obtained without drawing it twice
or changing a blend, use FinalColor. Capture immediately after RenderCore,
including when the visible Present is throttled. A 60 Hz recording uses the
simulation's frame ID (800 stereo sample frames per tick at 48 kHz), not
wall time, a fence number or a swap count. Audio stays in CelesteRec.

**Managed boundary.** Keep resolving the device in one version-checked FNA
adapter, not separately in every consumer. When the game is already drawing
to a desired target, the adapter can tag `BorrowColorTarget(slot)` before it
is unbound. This avoids rebinding an RT solely to query a native handle
(as in the current D3D11 capture path), which can discard its contents.
Use `BorrowTexture` for a known FNA object not currently bound. The adapter
must validate the FNA binding; never pass a managed object address as a
native texture. Modules sharing a frame share a single ordered recorder.

Example command sequence (pseudocode, same device, ordinary FNA draws elided):

```text
BeginFrame(frameId, tick, pts=tick, timebase=1/60)
  Tag(BackgroundBeforeDistort, BorrowColorTarget(0), viewport)
  BeginPass("GI.Down4[0]")
    Dispatch(down4, ceilDiv(dstExtent, localSize),
             [sampled(src, pointClamp), storageWrite(dst)], {srcExtent, dstExtent})
    Checkpoint([dst], floatPolicy)
  EndPass()
  ... remaining GI, game composition and HUD draws ...
  Tag(FinalColor, BorrowBackbuffer(), viewport)
  BeginPass("Rec.Pack")
    FillBuffer(slot.map, 0)
    Dispatch(pack, (320,180,1), [inputs, readWrite(slot.map), write(slot.detail)], meta)
  EndPass()
  if historyValid:
    BeginPass("Rec.Search")
      Dispatch(search, (80,45,1), [readWrite(slot.map), read(previous.map)], cameraDelta)
    EndPass()
  read = RequestReadback([slot.map, slot.detail.prefix])
  slot.done = Submit()
EndFrame()    # no mandatory Present
on completion: MapReadback(read); consume or request the full valid detail range; Unmap()
```

Each binding identifies its **set and binding number** explicitly. Do not
infer them from whichever samplers happen to be bound by FNA.
For each plane or buffer range use an access enum (sampled, storage read,
write, read-write, transfer or host) and a content policy (preserve or
overwrite). History validity and optional resources belong to the recorded
constants or a kernel variant; never depend on stale descriptor contents.

## Vulkan lowering

1. Check that the selected [queue supports compute](https://docs.vulkan.org/refpages/latest/refpages/source/VkQueueFlagBits.html).
   Use the existing graphics queue; do not add a second queue or a global
   wait. Request the required [image usage](https://docs.vulkan.org/refpages/latest/refpages/source/VkImageUsageFlagBits.html)
   at allocation, query actual format support and load the compute entry
   points. Unsupported storage on an existing RT means sample it and write
   another image, then copy back or composite using graphics.
2. Materialize deferred clears, end the active native render pass, preserve
   needed contents and [dispatch outside it](https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdDispatch.html).
   Extend the driver's access tracking, buffer creation and lifetime lists;
   include the compute stage in dependencies. Allocate bindings per in-flight
   submission, never edit a set still in use. Restore the logical FNA targets
   and invalidate affected state caches so the next draw rebinds correctly.
3. Derive [dependencies](https://docs.vulkan.org/guide/latest/synchronization_examples.html)
   from overlapping accesses, including **write → write at the same layout**.
   Start conservatively with whole-image tracking where the driver only
   tracks one layout. Reject incompatible simultaneous aliases. Examples:

   | Producer → consumer | Required order / visibility |
   | --- | --- |
   | color output → compute sample | color writes → shader reads; transition to sampled layout |
   | transfer fill → Pack | transfer writes → compute storage reads and writes |
   | Pack → Search / Scatter iteration → next iteration | shader writes → shader reads/writes; storage images may stay GENERAL |
   | compute → FNA composite | storage writes → fragment reads or transfer read then copy to destination |
   | compute → CPU | shader write → transfer read → staging write → host read; wait for ticket, invalidate non-coherent ranges before mapping |

4. Submit the prefix without Present when the encoder needs progress.
   A fence per batch works; timeline support is an optimization. No
   `DeviceWaitIdle` on the steady-state path. Feature-gate external export
   separately: adapter identity, handle types, plane layout, ownership and
   ready/recycle signals must **all** agree with the consumer. A Vulkan
   texture is not a D3D11 NVENC input by virtue of being on the same GPU.

## First integrations and acceptance

- **GI:** keep masks, lights and final composition as existing draws first.
  Port one reduction to ping-pong compute (no in-place feedback), compare
  every level, then move Trace/Scatter. Require a matching original draw
  immediately after compute, including sampler, blend and target state.
- **Software encoder front end:** keep three owned slots. Per frame fill map,
  Pack(320,180,1) with 4×4 threads, optionally Search(80,45,1) using the
  previous valid grid, then stage the map and first 512 detail blocks.
  The existing 1024-thread Search needs a smaller tiled variant or fallback
  on devices below that limit. Validate count ≤ 57,600; on overflow of the
  staged prefix copy exactly count × 96 × 2 bytes from the **same slot**.
  Each cell is 64 Y + 16 U + 16 V samples when nonuniform. Do not reuse a
  slot until history, optional Expand, and CPU consumption are done. Cut
  history on discontinuity/ForceHD. Exercise count 0, 512, 513 and a full
  screen, multiple renders without Present and ring backpressure.
- **Hardware encoder:** validate logical 10-bit Y and interleaved UV planes
  against the existing converter before any native sharing. A portable
  fallback is two buffers with explicit strides and readback. External
  handles, multi-queue scheduling, GPU bitstream coding and a second
  rendering backend are not prerequisites for the first two milestones.
