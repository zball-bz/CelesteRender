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

The synthetic CTest uses a real Vulkan device but no game assets. It exercises
pre-roll, resource creation and disposal, unbinding a sampler, backbuffer resize,
clear-only frames, a one-level RGB mismatch, tolerance and incomplete inputs.

## Record a Celeste fixture (Windows)

```powershell
python tools/capture.py captures/1a.crtrace --frames 8
python tools/capture.py captures/1a-gi.crtrace --gi --at 150 --frames 16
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
| `CELESTERENDER_MAX_MB` | `2048` | Cap on command bytes in MiB, including warm-up. PNGs are extra. |

The command writer starts at device creation even in trigger mode. Texture
uploads, effects and state often originate hundreds of frames before the
scene of interest. Even a short Celeste trace can take hundreds of MiB.
At each selected present the instrumented build reads the Color (RGBA8)
backbuffer **before** presentation, forces alpha to opaque and saves a
lossless `reference-<present>.png`. It seals `commands.bin` at the last
selected present, then writes `manifest.txt` with the frame range, byte
count and CRC32. Missing manifests mean incomplete captures. Synchronous
readbacks are intentional; this is not a game performance benchmark.

The command codec is derived from the pinned [FNA3D recorder and player](https://github.com/FNA-XNA/FNA3D/tree/2a6f8586c8d032da18f707eb340bfbef26d1ff8b/replay).
[Our integration patch](../patches/render-replay.patch) is applied only to
the staged sources. This is a local, versioned regression format, not a
general-purpose interchange format. Use trusted captures only; the checksum
detects accidental truncation or corruption, not hostile input. Bundles
include game textures, shader bytecode and buffer data. Keep them local.

Replay tests changes **below** the FNA3D API. It does not rerun C# game logic,
reload edited mod shaders, record audio or see GPU work submitted directly
outside FNA3D. New native compute passes will need their own recorded inputs
or an explicit insertion point in the player.
