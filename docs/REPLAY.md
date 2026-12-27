# Render replay

Record once on a known-good build, then run exactly those **FNA3D commands**
on a candidate build. The score is against the actual game backbuffer from
the capture run, **not** an earlier replay. Replays need a GPU and a working
SDL video driver, but no Celeste, Steam, TAS or map files. The SDL window is
hidden unless you pass `--show`.

## Build

This is an opt-in developer build. Run from the repository root after
initializing submodules as in the [build instructions](../README.md).

```powershell
cmake -S . -B build/replay -G "Visual Studio 17 2022" -A x64 -DCELESTERENDER_REPLAY=ON
cmake --build build/replay --config Release --parallel 4
ctest --test-dir build/replay -C Release --output-on-failure
$player = ".\build\replay\fna3d\Release\celesterender-replay.exe"
```

For Linux with SDL2 development files, configure with
`cmake -S . -B build/replay -DCMAKE_BUILD_TYPE=Release -DCELESTERENDER_REPLAY=ON`.
The single-config executable is `build/replay/fna3d/celesterender-replay`.
Do not enable upstream `TRACING_SUPPORT` alongside this option.

The synthetic CTest uses a Vulkan device but no game assets. It exercises
pre-roll, target reuse, multiple attachments, marker boundaries, clear-only
passes, resize, non-finite values, tolerances, size limits and incomplete
inputs. Its negative case changes hidden alpha and HDR while keeping every
displayed pixel identical. To also replay the exact synthetic pass fixture
on other installed drivers, set `$env:CELESTERENDER_TEST_DRIVERS="D3D11;OpenGL"`
before running CTest.

## Record a Celeste fixture (Windows)

```powershell
python tools/capture.py captures/1a.crtrace --frames 8
python tools/capture.py captures/1a-gi.crtrace --gi --at 150 --frames 16
python tools/capture.py captures/1a-gi-passes.crtrace --gi --at 150 --frames 3 --passes
```

Use Python 3.9+ and an initialized x64 Everest install with CelesteTAS.zip.
The helper looks in `../Celeste-dev` by default; pass `--game PATH` or
`--bin PATH` to change the game directory or instrumented binary directory.
Steam builds require Steam to be running. The helper copies the runtime and
Content into a disposable instance with separate saves, installs the trace
library **there only**, runs [the short 1A TAS](../tests/walk-1a.tas) and exits.
It needs temporary disk space for this copy. Only CelesteTAS and, with
`--gi`, the unpacked `Mods/CelesteGI` are included.

Use `--tas PATH` for a self-contained TAS (only the named file is copied).
`--at N` polls DebugRC for the TAS to reach or pass N and then signals capture.
This is a scene locator, **not an exact TAS-frame breakpoint**. A trace frame
is a call to SwapBuffers, not an update or a unit of IGT. Loading, hitstop and
fast-forward can change the mapping. Reuse the **same capture** to compare
builds; don't rerecord it for every test.

With `--passes`, the trigger selects the **next complete present** so no
early pass is missed. Use a short range. One local 1A GI sample added about
36 MiB per present for the uncompressed outputs, on top of command history.
For a graphics-only scene omit `--gi`; no mod changes are needed.

## Replay and diagnose

```powershell
& $player captures/1a-gi.crtrace
& $player captures/1a-gi.crtrace --show --frame 5
& $player captures/1a-gi.crtrace --driver D3D11 --tolerance 1 --out out-d3d
```

- Default: Vulkan, all selected frames, exact RGB. `--driver` also accepts
  `D3D11` or `OpenGL` where available. Cross-driver rounding differences
  are possible. Select an explicit tolerance in 8-bit channel units (0–255).
- `--frame N` selects a zero-based frame **within the reference range**.
  Replay still executes the prefix from device creation to rebuild GPU state.
  `--show` holds the last requested image until a keypress or window close.
- `--out NEW_DIR` writes `frames.csv` and, for failures, `actual-*.png`
  and `diff-*.png` (absolute per-channel differences amplified 8× and
  clamped). Add `--dump-all` to keep every actual image. Use fresh directories;
  captures and reports never overwrite prior runs.
- Exit **0**: all requested frames match; **1**: pixel mismatch; **2**:
  invalid input, interrupted replay or operational failure. CSV rows include
  the relative frame, absolute present number, dimensions, mean absolute
  RGB error, maximum channel error, changed pixels and pixels over tolerance.
  A pixel fails when **any** channel exceeds the threshold.

## Pass diagnostics

```powershell
$trace = "captures/1a-gi-passes.crtrace"
Import-Csv "$trace/passes.csv" | Where-Object frame -eq 0 | Format-Table pass,slot,target,name,format,width,height
& $player $trace --out exact
& $player $trace --frame 0 --pass Trace --out lighting --dump-all
& $player $trace --frame 0 --pass 26
& $player $trace --frames-only
& $player $trace --driver D3D11 --tolerance 1 --float-atol 0.002 --out cross-driver
```

- Pass captures are detected automatically. Default: check **every**
  attachment and final frame, with zero tolerance. `--pass` takes a zero-based
  ordinal per present or an exact label (all occurrences). The label may
  be a technique such as `Trace`, not the mod's method name. A filter still
  checks the final frame and executes all preceding draws and diagnostic
  reads. An absent selection, or a pass filter on a v1 trace, exits 2.
- `--frames-only` is a control: verify stream integrity but do not issue
  pass readbacks during playback. Compare only the final RGB. This is useful
  to catch changes in behavior caused by additional synchronization.
- `--tolerance` applies to 8-bit outputs including offscreen alpha.
  `--float-atol` and `--float-rtol` apply to float outputs only. Both default
  to 0. The cross-driver example is a diagnostic policy, **not** a universal
  error bound. Keep the exact report and inspect the first divergence.
- The capture's `passes.csv` indexes `passes.bin`: `command_offset` points
  to the closing command; `data_offset` and `bytes` select the native image.
  The report's `passes.csv` adds MAE, peak, pixel counts, non-finite channel
  count and the first bad coordinate, channel (zero-based), expected and
  actual values. A pass with two attachments has two rows. Target 0 is the
  backbuffer. Names and ordinals are not interchangeable across captures.
- On mismatch, `--out` writes native `expected-pNNNN-sS-PPPPPPPP.bin` and
  `actual-…bin` (pass, slot, absolute present), their PNG previews and
  `diff-…png`. Add `--dump-all` for actual files even on a match. Previews
  are opaque and clip floats to [0,1]; one-channel data is grayscale.
  Red marks over-threshold pixels, including alpha-only differences;
  gray marks changes within tolerance. **Compare the raw values, not the
  preview.**

For example, on an RTX 4090 a three-present 1A GI recording contained 111
outputs. Vulkan replay matched all of them. On D3D11 the first difference
was `Trace` (pass 26) in RGBA16F. Two of the three final images still matched
exactly. A final-frame-only check would have missed those intermediate
differences. This is an example from one capture, not a fixed pass list.

## Local regression suite

To rerun a local suite whenever the renderer changes:

```powershell
cmake -S . -B build/replay -DCELESTERENDER_TEST_TRACES:PATH=captures
cmake --build build/replay --config Release --parallel 4
ctest --test-dir build/replay -C Release --output-on-failure
```

Each direct child named `*.crtrace` becomes an exact Vulkan test. Use
`-DCELESTERENDER_TEST_TRACES:PATH=` to disable local fixtures.

## Native capture protocol

The instrumented FNA3D library is idle unless `CELESTERENDER_CAPTURE` is
set **before device creation**. For manual capture set it to the path of a
new directory (existing parent), launch your test copy of the game and set
the following environment variables as desired:

| Variable | Default | Meaning |
| --- | --- | --- |
| `CELESTERENDER_START` | `0` | First zero-based present, or `trigger` to wait for a file named `start` inside the capture directory. |
| `CELESTERENDER_FRAMES` | `1` | Number of consecutive reference frames to capture. |
| `CELESTERENDER_PASSES` | `0` | `1` records logical color pass outputs (v2). With `trigger`, start one present after the signal is observed. |
| `CELESTERENDER_MAX_MB` | `2048` | Combined cap in MiB for commands including warm-up and optional pass data. PNGs and indexes are extra. |

The command writer starts at device creation even in trigger mode. Texture
uploads, effects and state often originate hundreds of frames before the
scene of interest. Even a short Celeste trace can take hundreds of MiB.
At each selected present the instrumented build reads the Color (RGBA8)
backbuffer **before** presentation, forces alpha to opaque and saves a
lossless `reference-<present>.png`. It seals `commands.bin` at the last
selected present, then writes `manifest.txt` with the frame range, byte
count and CRC32. Missing manifests mean incomplete captures. Synchronous
readbacks are intentional; this is not a game performance benchmark.

With pass capture on, FNA3D tracks target bindings and closes a logical
pass at a target switch, reset, present or explicit marker. To name or
split a pass, flush deferred draws, bind its target and call
`FNA3D_SetStringMarker(device, "CR:pass GI.Trace")` **before** drawing it.
Supported offscreen outputs are tightly packed, non-MSAA 2D RGBA8, BGRA8,
sRGB RGBA8, A8 and 1-, 2- or 4-channel half/float textures at level zero.
Depth/stencil is not compared. Unsupported color outputs abort capture; do
not treat an incomplete directory as a fixture. See the [pass design](PASS-REPLAY.md).

The command codec is derived from the pinned [FNA3D recorder and player](https://github.com/FNA-XNA/FNA3D/tree/2a6f8586c8d032da18f707eb340bfbef26d1ff8b/replay).
[Our integration patch](../patches/render-replay.patch) is applied only to
the staged sources. This is a local, versioned regression format, not a
general-purpose interchange format. Use trusted captures only; the checksum
detects accidental truncation or corruption, not hostile input. Bundles
include game textures, shader bytecode and buffer data. Keep them local.

Replay tests changes **below** the FNA3D API. It does not rerun C# game logic,
reload edited mod shaders, record audio or see GPU work submitted directly
outside FNA3D. The [compute extension](COMPUTE.md) does record its native
operations (v3). Its kernels, bindings and upload data are part of the trace.
Vulkan is required to replay v3. For earlier graphics recordings, opt in to
replacing the GI reduction with `--compute-down4` or `--compute-down4-copy`.
The local CTest suite detects v2 Down4 color checkpoints and exercises both
paths and a control without pass readbacks.
