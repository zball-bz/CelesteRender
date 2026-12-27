# Pass capture and replay

Goal: when a renderer change breaks an image, identify the **first observed
bad output**, even if a later draw covers it. Compare to the live capture, not
to another build's replay, and never feed reference pixels into subsequent
draws. This is an API-level test, not a GPU command buffer capture or a game
simulation. See [running it](REPLAY.md) and the [GPU API proposal](GPU-API.md).

## Graphics prototype (v2)

A logical graphics pass is a nonempty sequence of color clears and/or draws
with one set of color attachments. Close it **before** SetRenderTargets,
ResetBackbuffer, SwapBuffers or an explicit
`FNA3D_SetStringMarker(device, "CR:pass GI.Trace")`. Such a marker also
names the following pass on the current target. Other markers do nothing.
An empty bind is not a pass. Multiple additive lights on one target stay
together. A marker can split them without a target change; flush SpriteBatch
first. Without a marker, use the last drawn effect technique (or a fallback).
Names are diagnostic, not identities. This does not count native Vulkan
render passes: drivers can split, merge or defer them.

1. Track 2D render target creation, disposal, binds and effects from **device
   creation**, including warm-up. Assign monotonically increasing target IDs;
   pointers and recycled FNA trace slots are not persistent IDs. ID 0 is the
   backbuffer. Track each attachment slot separately.
2. Choose whole presents. In trigger mode arm on observing the file at a
   swap and select the **next** present, not an already half-rendered frame.
   Start the pass ordinal at 0 for each present. Before the boundary command
   mutates state, materialize pending clears and synchronously read each
   output in slot order, bypassing the recorder. No reads during warm-up.
3. Reconstruct boundaries independently from the same FNA commands in the
   player. Check command position and output metadata **before** comparing
   samples. A missing/extra attachment, different layout or incomplete stream
   is an operational error, not a pixel difference or a skipped success.
4. Still check the displayed RGB at Present. A pass can fail while this
   image matches. Replay from device creation, including for `--frame` and
   `--pass`; these are comparison filters, not standalone GPU snapshots.
   A frames-only control run omits diagnostic pass reads, detecting changes
   hidden by extra synchronization.

### Storage

- Leave the pinned `commands.bin` encoding unchanged. Normal capture still
  writes v1, pays no pass readback cost and works with old fixtures. A v2
  manifest additionally commits the attachment count, length and CRC32 of
  `passes.bin`. Check both streams before replay. Seal the manifest last.
  The MiB limit covers the two binary streams, not the PNGs or reports.
- One native-endian sidecar record per output: command byte offset (u64);
  absolute present, pass ordinal, attachment slot, target ID, width, height,
  FNA surface format, draw count, color clear count, boundary kind (ten
  u32); then a zero-padded 64-byte diagnostic name. Boundary codes are
  1 = bind, 2 = reset, 3 = present, 4 = marker. See the
  [112-byte record](../replay/passes.h) and [format map](../replay/passes.c).
  A tightly packed
  base-level image immediately follows. No pointer, driver handle, row
  padding, gamma conversion or floating-point quantization. Records for
  multiple targets share pass ordinal and command position. A CSV index
  gives the exact payload offsets.
- Validate all written 2D non-MSAA color outputs in supported formats.
  Preserve offscreen alpha and RGB even under alpha zero. For the displayed
  backbuffer use the same opaque RGB convention as the PNG verifier. No
  depth/stencil comparison, cube faces, implicit MSAA resolves, arbitrary
  subresources or native work submitted outside FNA3D. Fail a requested
  capture of an unsupported color output rather than inventing pixels.
  Start from defined inputs: discard plus a partial draw may expose
  undefined contents; clear or preserve if reproducibility is needed.

### Verdict

Default exact numeric comparison. For RGBA8, use absolute code-value error
including offscreen alpha. For float16/32, widen to double and test each
channel against `atol + rtol * abs(reference)`; signed zeros compare equal,
NaN or infinity on either side always fails. Keep raw data for diagnosis;
the amplified PNG is only a visualization. Report first bad frame, pass,
slot, label, pixel and channel, plus error and count metrics. A mismatch is
exit 1. Incomplete coverage, bad input, failed I/O or a filter matching
nothing is exit 2. Don't silently widen thresholds for another GPU.

## Extending the stream to compute (design, not v2 support)

The extension in [GPU-API.md](GPU-API.md) is also a recording vocabulary.
Hook it at the **same ordered point** as FNA commands. Introduce a new
version with length-delimited operations, stable IDs with generations and a
feature manifest. Reject unknown required operations, binding layouts,
unsupported capabilities and unrecorded external dependencies.

| Record | Contents required to reconstruct it |
| --- | --- |
| Resource / kernel | creation descriptors and usages, alias/borrow of an FNA ID, lifetime, initial data, SPIR-V content plus entry point, specialization and layout; deduplicate immutable blobs |
| Frame / tap | simulation ID, timebase, semantic view, source rect, alpha, color/range, camera/cut metadata. Multiple frames may precede one Present. |
| Update / transfer | exact bytes and destination offsets, fills, copies, resolves, logical row sizes and plane layout, ordered relative to dispatches |
| Pass / dispatch | semantic path and occurrence, kernel, group dimensions, immediate constants, all bindings including reads, ranges and access. Record actual operands, not a callback into the mod. |
| Output / submit | valid output subranges and comparison type, producer/consumer edges, batch completion order. Recompute barriers locally. Replace external sinks with observed plane/bitstream boundaries. |

For isolated re-execution, walk reads backwards to their last writers.
A partial write or load-preserve adds a dependency on the previous version;
a proven full overwrite breaks it. Include history, clears, uniforms, sampler
state and prior attachments needed for blending. At a chosen cut save only
live-in versions, rebuild bindings and replay the dependency closure. Without
those inputs, **replay the prefix**; a screenshot of a pass is not an input
checkpoint. Run the recorded kernel as the baseline. An explicit replacement
kernel must have a compatible interface and record its own content ID.

### Output oracles

- **GI:** compare masks exactly per channel, HDR fluence and every reduction
  level in linear floating point, then the composed color. Label repeated
  iterations by occurrence. This distinguishes a broken reduction from a
  tonemapping difference. Include dark scenes, additive lights, water and a
  camera/domain shift.
- **Encoder:** compare defined integers, not allocator artifacts. Pack uses
  atomic allocation, so equal frames can have different detail order.
  Validate the count, unique/in-range indices and coverage. Walk cells in
  raster order; compare each uniform cell or dereference its 96 samples and
  compare those. Ignore only unwritten capacity, never the counter or
  referenced data. Compare Search hints by block, not by append order.
  Check both logical 10-bit planes of Expand (strides excluded; validate
  padding bits separately), and compare timestamps/flags independently.
- **Coverage:** require a negative test changing an intermediate value while
  the displayed image stays identical, a corrupt/truncated sidecar test,
  same-driver exact replay, a frames-only control and a cross-driver run
  reporting observed errors. Keep captures local: they contain game assets.
