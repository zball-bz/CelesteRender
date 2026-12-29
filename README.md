# CelesteRender

An experimental, Vulkan-first rendering project for Celeste on **stock Everest**.
The aim is to keep Celeste, its simulation and existing FNA drawing calls intact
while giving lighting and capture code access to the same GPU device.

**Status:** the Everest 6662 FNA3D baseline, [render replay](docs/REPLAY.md)
and [Vulkan compute ABI 1](docs/COMPUTE.md) are available. The Down4 example
works both in replay and from a managed FNA mod. This is not a standalone
game or an installer. Building it needs no game assets and never modifies
a Celeste installation.

## Build the baseline

Requirements: Git, CMake 3.22 or newer, and a C compiler. Clone recursively so
FNA3D's own MojoShader and Vulkan-Headers dependencies are present.

```sh
git clone --recurse-submodules --shallow-submodules https://github.com/zball-bz/CelesteRender.git
cd CelesteRender
```

For an existing checkout, run `git submodule update --init --recursive` instead.

### Windows x64

With Visual Studio 2022 and the C++ desktop tools:

```powershell
cmake -S . -B build -G "Visual Studio 17 2022" -A x64
cmake --build build --config Release --target FNA3D --parallel 4
```

Output: `build/fna3d/Release/FNA3D.dll`. If CMake cannot find SDL2, the
x64/x86 MSVC build downloads the official SDL 2.28.5 development archive
into the build tree and verifies its SHA-256. To use a local SDK instead,
pass `-DSDL2_DIR=<path-to-SDL2-cmake-directory>` at configure time.

### Linux

Install SDL2 development files with a CMake package config (2.26 or later).
Then run:

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --target FNA3D --parallel 4
```

## Render regression testing

Build with `-DCELESTERENDER_REPLAY=ON` to record graphics commands and reference
frames, then replay them without launching Celeste. Add `--passes` to capture
intermediate color outputs, including HDR lighting and offscreen alpha. The
verifier reports the first different pass, attachment, pixel and channel,
even if the final frame matches. The default frame-only format still works.

- [Capture, replay and CTest](docs/REPLAY.md) — commands and diagnostics.
- [Pass boundaries and validation](docs/PASS-REPLAY.md) — what is recorded
  today, and how to extend it to compute and isolated replay.
- [GPU extension proposal](docs/GPU-API.md) — requirements from CelesteGI
  and CelesteRec, ownership, synchronization and fallbacks.

## Vulkan compute

Use `-DCELESTERENDER_COMPUTE=ON` for the extension alone or
`-DCELESTERENDER_REPLAY=ON` for compute plus capture and verification. The
default build above stays unchanged. [The API](include/CelesteRender.h)
uses FNA's device and queue, with sampled/storage images, storage buffers,
SPIR-V dispatch, copies and fence-backed readback without Present.
See [building, using and validating Down4](docs/COMPUTE.md).

The [emissive material experiment](experiments/emission/README.md) uses the
same API for direct lighting, face-specific one-bounce transport and a separate
optical pass. It is an offline study; no game captures or textures are tracked.
The optional [8A layered study](experiments/emission/core8a/README.md) adds
room-anchored parallax injection, moving emissive solids and a separate
transport reflectance without changing the default renderer.
The [FlatLight reference](experiments/emission/flatlight/README.md) instead
traces apertures, emissive materials and diffuse returns in a shared 2D grid.
It uses no depth projection or constant fill and includes independent controls
for testing illumination before bloom.
The [fixed-budget material solver](experiments/emission/fixedgi/README.md)
adds a native optical G-buffer, one shared reciprocal hierarchy, fixed
diffuse and boundary scans, and asset-free Vulkan regression checks.
For a GPU comparison without a game installation, follow its Windows/Linux
quick start and run `stress.py --compare --pad 64 --guard 40` from the lab
directory. The capture-based studies require additional local inputs.
The optional [PS-RHRC path](experiments/emission/fixedgi/phase/README.md)
extracts five signed phase-space moments at dielectric boundaries and
propagates finite-width strips through reflection, refraction and occlusion.
Run `python -B phase_check.py` in the same lab for the asset-free lens,
slit and multi-interface tests.

## Source pins

- [Everest 6662](https://github.com/EverestAPI/Everest/tree/322fb9e19d890564b997657fe362d8d44b1f338d) uses
  [FNA 24.01](https://github.com/FNA-XNA/FNA/tree/a5920865ab28dcd9d27fca22e03f2658e804b07b).
- [external/FNA3D](https://github.com/zball-bz/FNA3D/tree/2a6f8586c8d032da18f707eb340bfbef26d1ff8b)
  points to the fork's `everest-6662` baseline, initially the unmodified upstream
  `24.01` commit. The fork's `master` is left alone. The submodule commit,
  not the tip of either branch, determines what a checkout builds.
- Configuration fetches the [three patches used by Everest](https://github.com/EverestAPI/Everest-libs/tree/3311fc976af2c8e630eb14d250dcedc516b93df8/patches)
  for exclusive fullscreen, headless FNA3D and headless MojoShader. They are
  hash-checked and applied to a generated copy under `build/everest-6662/`.
  Edit the source submodule, not that copy. No patch is applied to the Git checkout.

## Next milestone

Compare lighting transport kernels against captured linear radiance, and
add a semantic verifier for the compact, atomically allocated output of the
[CelesteRec](https://github.com/zball-bz/CelesteRec) encoder front end.
