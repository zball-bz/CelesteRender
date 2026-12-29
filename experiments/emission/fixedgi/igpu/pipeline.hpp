#pragma once

// Additional standalone benchmark profiles. The original profiles keep
// their own shaders, dispatch geometry and input formats.
struct Pipelines : Fixed {
    using Fixed::Fixed;
    Detector tiled{};
    Buf shortTable{};
    ID ecoDirect{}, ecoReduce{}, ecoFaces{}, ecoBounce{};
    Kernels exactKernels{};
    ID optics32{}, optics16{}, reduce{}, direct32{}, direct16{}, faces{}, bounce8{}, bounce16{};

    void setupFixed(const std::vector<string> &methods, bool needHierarchy = false) {
        bool exact = false, full = false, low = false, eco = false;
        std::vector<string> original;
        for (const auto &m : methods) {
            if (m == "igpu-exact")
                exact = true;
            else if (m == "igpu")
                full = true;
            else if (m == "igpu-eco")
                eco = true;
            else if (m == "igpu-low")
                low = true;
            else
                original.push_back(m);
        }
        // The Phase and iGPU solvers can reuse the hierarchy without
        // creating the stock detector's 512-lane kernels.
        bool stockDisplay = !original.empty();
        if (needHierarchy)
            original.push_back("material");
        if (exact)
            original.push_back("packed");
        Fixed::setupFixed(original, stockDisplay);
        if (exact || full || low || eco)
            tiled = makeDetector(true);
        if (exact) {
            exactKernels = packed;
            exactKernels.nativeAtlas = true;
            exactKernels.leaf = kernel("igpu-leaf", {R, RW, R}, 24);
            exactKernels.tileX = kernel("igpu-tile", {R, RW, R}, 24);
            exactKernels.receive = kernel("igpu-receive", {R, R, RW, R, R}, 24);
        }
        if (!full && !low && !eco)
            return;

        if (original.empty()) {
            // Same bindings as a mixed batch. Reuse scratch between stages.
            // The largest return buffer stores two faces/volume records per
            // texel after the double-buffered 8 x 2 x 3 directional state.
            levels[0] = buffer(G * 48);
            ping[0] = buffer((2 * 8 * 512 * 2 * 3 + 2 * G) * 16);
            ping[1] = buffer(8 * 4 * G * 8);
        }
        U shared = (full ? 32u : low ? 20u : 12u) * 1024;
        if (api.caps.maxSharedBytes < shared)
            throw std::runtime_error("Insufficient workgroup shared memory for the selected iGPU profile");
        if (full) {
            optics32 = kernel("igpu-optics32", {R, R, W, W}, 16);
            direct32 = kernel("igpu-direct32", {R, R, RW, W}, 16);
        }
        if (low || eco)
            optics16 = kernel("igpu-optics16", {R, R, W, W}, 16);
        if (low)
            direct16 = kernel("igpu-direct16", {R, R, RW, W}, 16);
        if (full || low) {
            reduce = kernel("igpu-reduce", {R, R, W}, 16);
            faces = kernel("igpu-prepare", {R, R, W}, 16);
            bounce8 = kernel("igpu-bounce8", {R, RW, RW, RW}, 16);
            bounce16 = kernel("igpu-bounce16", {R, RW, RW, RW}, 16);
        }
        if (eco) {
            ecoDirect = kernel("eco-direct", {R, R, RW, W}, 16);
            ecoReduce = kernel("eco-reduce", {R, R, W}, 16);
            ecoFaces = kernel("eco-prepare", {R, R, W}, 16);
            ecoBounce = kernel("eco-bounce", {R, RW, RW, RW}, 16);
            auto words = load("kernels/igpu-angles.dat", 24 * 34 * 16);
            shortTable = buffer(U(words.size() * 4));
            pass("Native.Directions",
                 [&] { CR(api.UploadBuffer(c, shortTable.resource, 0, shortTable.bytes, words.data())); });
            finish();
        }
    }

    void ordinates(bool low, bool eco) {
        ID sweep = eco ? ecoDirect : low ? direct16 : direct32;
        int width = 320 + 2 * pad, height = 180 + 2 * pad;
        int samples = low ? 2 : 4, step = low ? 16 : 10;
        // The transverse taps require two upper halo rows
        // per column. Only the interior rows own the output and next carry.
        int rows = 64 - 2 * step;
        pass("Native.Atlas", [&] {
            // All missing angular planes read the same zero plane. A full
            // native projection still supplies every directional lobe.
            if (!projected)
                CR(api.FillBuffer(c, sources.resource, 0, G * 4, 0));
        });
        mark("material");
        int pc[] = {projected ? int(G) : 0, pad, guard, samples};
        pass("Native.Optics", [&] {
            dispatch(low ? optics16 : optics32, {grid, sources, levels[0], ping[0]}, pc,
                     ceildiv(width * height, 128));
        });
        mark("cones");
        pass("Native.Direct", [&] {
            for (int x = 0; x < width; x += step) {
                pc[0] = x;
                dispatch(sweep, {grid, levels[0], ping[0], ping[1]}, pc, ceildiv(width, rows), 1, 8);
            }
            dispatch(eco ? ecoReduce : reduce, {grid, ping[1], field}, pc, ceildiv(pitch(), 128));
        });
        mark("direct");
    }

    void runFixed(const string &m) {
        if (m != "igpu" && m != "igpu-low" && m != "igpu-exact" && m != "igpu-eco")
            return Fixed::runFixed(m);
        if (!native)
            throw std::runtime_error("iGPU profiles require native material input");
        if (m == "igpu-exact") {
            raster(true);
            transport(exactKernels, 8, {6, 6, 6, 6});
            diffuse(prepass, columns, 16, 16);
            receiver(tiled, 64, false);
        } else if (m == "igpu-eco") {
            ordinates(true, true);
            diffuse(ecoFaces, ecoBounce, 16, 16, 0, 32);
            receiver(tiled, 24, false, shortTable);
        } else {
            ordinates(m == "igpu-low", false);
            diffuse(faces, bounce16, 24, 40, bounce8);
            receiver(tiled, 48, false);
        }
    }
};
