# CelesteRender

An experimental, Vulkan-first rendering project for Celeste on **stock Everest**.
The aim is to keep Celeste, its simulation and existing FNA drawing calls intact
while giving lighting and capture code access to the same GPU device.

**Status:** the Everest 6662 FNA3D baseline and [render replay](docs/REPLAY.md)
are available. This is not yet a replacement renderer, an Everest mod or an
installer. The build uses no game assets and never modifies a Celeste installation.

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
frames, then replay them without launching Celeste. The verifier reports the
first different frame, can write pixel differences and returns a nonzero exit
code on regressions. See [capture, replay and CTest](docs/REPLAY.md) for a
Windows 1A example and the cross-platform native capture protocol.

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

Keep Vulkan work on FNA3D's device. Establish an explicit point between game
passes for recording compute commands, defining texture layout transitions
and resource lifetimes before adding GI. The long-term goal is to expose the
completed frame to [CelesteRec](https://github.com/zball-bz/CelesteRec) without
redrawing the HUD or relying on a custom Everest build.
