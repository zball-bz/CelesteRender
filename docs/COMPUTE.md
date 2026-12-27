# Vulkan compute ABI 1

[Header](../include/CelesteRender.h) · [Vulkan integration](../patches/vulkan-compute.patch) ·
[Down4 client](../examples/down4.c) · [Shader](../shaders/down4.comp) ·
[Managed example](../examples/Down4Pass.cs)

Run compute **between** FNA draws, using FNA3D's actual Vulkan device,
graphics queue and command buffer. The caller provides a program, resources,
access declarations and dispatch counts. FNA keeps ownership of its device,
graphics state, image layouts, native submission and object retirement.
There is no second device, queue handoff or per-dispatch CPU wait.

## Build

Start with a recursive checkout as in the [README](../README.md).
For the instrumented build with the player, tests and optional example:

```powershell
cmake -S . -B build/replay -G "Visual Studio 17 2022" -A x64 -DCELESTERENDER_REPLAY=ON
cmake --build build/replay --config Release --parallel 4
cmake --build build/replay --config Release --target celesterender-down4
ctest --test-dir build/replay -C Release --output-on-failure
```

For a non-recording library, configure a separate build with
`-DCELESTERENDER_COMPUTE=ON` instead of replay. Either configuration supports
the optional `celesterender-down4` target. Windows outputs are in
`<build>/fna3d/Release`; the Linux single-config player and FNA3D library
are in `<build>/fna3d`. Both options off gives the ordinary Everest baseline.

The example and tests embed the supplied SPIR-V, not an application shader
dump. With `glslangValidator` available CMake rebuilds from GLSL. Set
`-DCR_GLSLANG=/absolute/path/to/glslangValidator` if necessary. Without
it, CMake checks the GLSL source hash before using the shipped modules.
To refresh the fallbacks, run this for each of `shaders/down4.comp` and
`tests/affine.comp` and update their source hashes in CMakeLists.txt:

```sh
glslangValidator -V --target-env vulkan1.0 -Os shaders/down4.comp -o shaders/down4.comp.spv
spirv-val --target-env vulkan1.0 shaders/down4.comp.spv
```

## Host contract

1. Resolve the optional `CR_GetInterface` symbol from the **same** FNA3D
   used by the game. Call it with a live FNA3D device, `CR_COMPUTE_ABI`,
   `sizeof(CR_ComputeAPI)` and an output table. A missing symbol or
   `CR_UNSUPPORTED` means keep the graphics path. The context belongs to
   the device. ABI 1 calls, including polling, run on the device creation
   thread. Release resources before destroying that device.
2. Query the selected queue's limits and `QueryFormat`. Create kernels from
   trusted, validated Vulkan 1.0 SPIR-V with a literal workgroup size, a named
   compute entry point and one descriptor set (set 0). The supplied layout
   must match the shader, including read/write access. It is **not** a full
   SPIR-V reflection or validation service. Up to 16 individual bindings,
   no descriptor arrays or specialization constants. Binding numbers may be
   sparse. Pass resources in **layout order**; `groups` are workgroup
   counts, not pixel counts. Push constants are copied and sized in bytes.
3. Flush SpriteBatch and bind the intended FNA target. Within
   `BeginPass(label)` / `EndPass()`, borrow live single-sample, single-level
   2D textures, the current color attachment or the pre-present backbuffer.
   Use `DescribeImage` for actual usage. Do not call FNA or dispose borrowed
   objects inside a compute pass. Always end an opened pass, including on
   failure. A borrow expires at EndPass; retain a created image for history.
4. For an existing sampleable RT, request storage **before allocation** with
   `SetTargetStorage` or use a scratch storage image followed by
   `CopyImage`. The setting is per device and format, not retroactive;
   disable it with the same call and 0. The renderer checks the exact
   size/usage combination. ABI 1 typed storage supports Color, Single,
   Vector4 and HalfVector4/HdrBlendable where advertised. Backbuffer access
   is typically via transfer. Copies are whole, equal-format, same-size
   images; no resampling or color conversion. Do not alias sampled and
   writable views in one dispatch. A single RW binding is explicit.
5. Use storage buffers for structured data. Byte offsets and lengths are
   multiples of four; descriptor offsets must also satisfy
   `caps.bufferAlignment`. Upload copies caller bytes, fill repeats a 32-bit
   word, and copy rejects in-place operations. Image-to-buffer copy uses
   tightly packed uncompressed texels and an offset aligned to a texel and
   four bytes. Round the buffer capacity, not the row pitch, up to a
   multiple of four (e.g. 5×3 R16F writes 30 bytes into a 32-byte slot).
   Only initialized ranges are meaningful.
6. FNA can submit the commands on its next Present. For independent progress,
   allocate readback buffers and copy the desired ranges inside the pass,
   then `Submit` **after** EndPass. Poll or wait on the returned ticket,
   map completed readbacks, consume, unmap and release. Map does not wait.
   A readback represents the latest copy to that slot; do not overwrite
   unconsumed data. The [fixture](../tests/compute_fixture.c) rotates three
   slots without ever presenting in its normal test. An old ticket remains
   valid after FNA recycles the command buffer. Release owned images,
   buffers, kernels and tickets outside a pass; GPU destruction is deferred.
   Pass-local image handles are not owned by the client.

The backend ends native render passes and materializes deferred clears
before dispatch. It uses [Vulkan dependencies](https://docs.vulkan.org/guide/latest/synchronization_examples.html)
for storage, transfer and host access, and makes sampleable images ready
for a later graphics draw at EndPass. Compute descriptors are allocated
per dispatch and recycled at command-buffer fence completion. The current
allocator uses coherent host-visible buffers, preferring device-local memory
for storage. No external-memory export or hardware-encoder handoff is implied.

## Validate a real graphics recording

First take a [graphics-only 1A GI fixture](REPLAY.md) with pass outputs.
The optional substitution is in the **player**, not a driver-wide heuristic.
It recognizes the two-technique SkyPrep/Down4 effect, reads SourceSize and
TargetSize, tracks the texture at s3 and checks the fullscreen quad and
target dimensions. It consumes the recorded draw arguments but dispatches
instead of issuing that draw. There is no reference image injection.

```powershell
$player = ".\build\replay\fna3d\Release\celesterender-replay.exe"
$trace = "captures/1a-gi-passes.crtrace"
& $player $trace --compute-down4 --out direct
& $player $trace --compute-down4-copy --out scratch
& $player $trace --compute-down4 --frames-only --out control
```

The direct path opts new RGBA16F targets into storage; the copy path
intentionally leaves them alone. Both produce the **original FNA texture**
for the next reduction and the rest of the scene. `down4.csv` includes the
replaced command offset, dimensions and actual route. With v2, dispatch
coverage must match the number of Down4 outputs in selected presents.
A missing reduction is an error, not a passing fallback. The control
omits diagnostic pass readbacks; it still executes all compute work.
A v1 trace can check only final frames.

One RTX 4090 recording produced two chains per present:
320×180 → 80×45 → 20×12 → 5×3 → 2×1 → 1×1. Each output uses the arithmetic
mean of its **valid** texels only, including alpha. Each stage reads the
previous half-float result and sums in FP32. This preserves the original
repeated filter, not necessarily the exact global mean when edges are
partial. Over three presents both paths matched all 111 stored outputs
byte for byte, including 30 reductions, with zero tolerance. This is not
a guarantee of bitwise equivalence between GPUs. The asset-free tests
also cover odd, one-dimensional, negative and HDR inputs.

## Call it from an Everest mod

The example is opt-in. Build the adapter, include `examples/Down4Pass.cs`
in the .NET 8 mod project and place the adapter next to the matching native
FNA3D library in a **disposable test installation**. Use an absolute path to
`celesterender-down4.dll` or `libcelesterender-down4.so`. The adapter uses
the public table; only the small C# bridge knows the two FNA 24.01 field
names. It never extracts private Vulkan structures.

```csharp
// Once, on the render thread, before creating the reduction targets:
var down4 = CelesteRender.Examples.Down4Pass.TryCreate(graphicsDevice, adapterPath);

// For each level, after previous batches have ended:
if (down4 != null)
    down4.Run(source, destination);
else
    DrawOriginalDown4(source, destination);

// On teardown, before the device is destroyed:
down4?.Dispose();
```

Recreate the example on device replacement. If an adapter is absent, its
ABI does not match, or the selected backend has no compute support,
`TryCreate` returns null. Invalid dispatches after successful initialization
are reported instead of quietly switching algorithms.

An instrumented build records these calls as [native v3 commands](PASS-REPLAY.md).
Replay v3 directly without replacement flags or the adapter; the recording
already contains the kernel. Render-target checkpoints count dispatches
in the CSV `draws` column when `end=compute`. The normal game installation
and the FNA3D submodule do not need edits to run the regression suite.
