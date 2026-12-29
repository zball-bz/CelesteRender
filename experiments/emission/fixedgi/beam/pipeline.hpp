#pragma once

// The beam path shares material rasterization, the optical grid, detector
// and capture format. The older interface projection is not run on top.
struct BeamPipelines : Pipelines {
    using Pipelines::Pipelines;
    static constexpr U EdgeLimit = 16384;
    static constexpr U Depth = 9; // matches DEPTH in build.py
    static constexpr U Width = 16 - Depth + 1;
    struct Parameters {
        int pad, guard, order, bounce;
        int mode, diagonal, first, parity;
    };
    Buf edgeBank{}, edgeCount{}, map{}, cells{}, carry{}, arrivals{}, launches{}, sectors{}, last{};
    ID topology{}, source{}, sweep{}, scatter{}, collect{};

    static bool isBeam(const string &method) {
        return method == "beam" || method == "beam-flat" || method == "beam-live";
    }

    void setupEdges() {
        if (edgeBank.resource)
            return;
        edgeBank = buffer((1 + 128 + EdgeLimit) * 16);
        edgeCount = buffer(2 * sizeof(U), CR_BUFFER_READBACK);
        map = buffer(G * 16);
        if (!tiled.classify)
            tiled = makeDetector(true);
    }

    void setupFixed(const std::vector<string> &methods, bool needHierarchy = false) {
        std::vector<string> other;
        for (const auto &s : methods)
            if (!isBeam(s))
                other.push_back(s);
        Pipelines::setupFixed(other, needHierarchy);
        if (other.size() == methods.size())
            return;
        if (api.caps.maxSharedBytes < 28672)
            throw std::runtime_error("Beam sweep needs 28 KiB of workgroup storage");
        setupEdges();
        if (!ping[0].resource) {
            ping[0] = buffer(12 * G * 4);
            ping[1] = buffer(3 * P * 16);
        }
        cells = buffer(G * 6 * 16);
        // std430: two uvec2 and a uint, rounded to a 24 byte packet.
        carry = buffer(2 * 4 * 512 * 16 * 2 * 24);
        arrivals = buffer(EdgeLimit * 64 * 24);
        launches = buffer(arrivals.bytes);
        sectors = buffer(4 * G * 4 * 16);
        last = buffer(5 * G * 16);
        topology = kernel("beam-layout", {R, R, W, RW}, 32);
        source = kernel("beam-prepare", {R, R, R, R, W}, 32);
        sweep = kernel("beam-sweep", {R, RW, R, W, W, R}, 32);
        scatter = kernel("beam-scatter", {R, R, W}, 32);
        collect = kernel("beam-resolve", {R, R, W, RW}, 32);
    }

    void checkEdges(U limit = EdgeLimit) {
        const void *p = nullptr;
        CR(api.MapReadback(c, edgeCount.resource, &p));
        U number = *static_cast<const U *>(p);
        U invalid = static_cast<const U *>(p)[1];
        CR(api.UnmapReadback(c, edgeCount.resource));
        if (number > limit)
            throw std::runtime_error("Dielectric edge capacity exceeded: " + std::to_string(number));
        if (invalid && limit == EdgeLimit)
            throw std::runtime_error("Beam requires air/water eta=.75, no finite sky window, and stock rates for live");
        if (invalid & 1u)
            throw std::runtime_error("Phase requires a valid refractive index and no finite sky window");
        if (invalid & 2u)
            throw std::runtime_error("Phase moment is outside the FP16 range");
        if (invalid)
            throw std::runtime_error("Phase contribution exceeds the fixed-point accumulator range");
    }

    void runFixed(const string &method) {
        if (!isBeam(method))
            return Pipelines::runFixed(method);
        if (model != 2)
            throw std::runtime_error("Beam profiles support the water material family only");

        importMaterials();
        const int width = 320 + 2 * pad, height = 180 + 2 * pad;
        const U groups = ceildiv(width * height, 128);
        const bool live = method == "beam-live";
        Parameters pc{pad, guard, 0, 0, live ? 2 : int(method == "beam-flat"), 0, 0, 0};
        pass("Beam.Surface", [&] {
            CR(api.FillBuffer(c, edgeBank.resource, 0, sizeof(U), 0));
            dispatch(topology, {grid, interfaces, map, edgeBank}, pc, groups);
        });
        mark("surface");
        // One response pole at a time. Each iteration consumes only the
        // previous iteration's incident flux. A strip crosses the entire domain.
        static const char *parts[4][4] = {
            {"direct0", "return01", "return02", "return03"},
            {"direct1", "return11", "return12", "return13"},
            {"direct2", "return21", "return22", "return23"},
            {"direct3", "return31", "return32", "return33"},
        };
        for (int order = 0; order < (live ? 2 : 4); ++order) {
            pc.order = order;
            for (int bounce = 0; bounce < 4; ++bounce) {
                pc.bounce = bounce;
                pass("Beam.Transport", [&] {
                    if (bounce != 0)
                        dispatch(scatter, {edgeBank, arrivals, launches}, pc, EdgeLimit);
                    dispatch(source, {grid, sources, map, last, cells}, pc, groups);
                    for (int d = 0; d < width + height - 1; d += Depth) {
                        int first = std::max(0, d + 1 - height);
                        int end = std::min(width, d + int(Depth));
                        pc.diagonal = d;
                        pc.first = first;
                        pc.parity = (d / Depth) & 1;
                        dispatch(sweep, {cells, carry, launches, arrivals, sectors, edgeBank}, pc,
                                 ceildiv(end - first, Width), 1, 4);
                    }
                    dispatch(collect, {grid, sectors, last, field}, pc, groups);
                });
                mark(parts[order][bounce]);
            }
        }
        detect(tiled, 48);
    }
};
