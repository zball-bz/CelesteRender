#pragma once

struct PhasePipelines : BeamPipelines {
    using BeamPipelines::BeamPipelines;
    // Bounded scratch, independent of the number or identity of emitters.
    static constexpr U PhaseLimit = 4096;
    static constexpr U Values = 8 * 4 * 5 * 4; // fans, bands, basis terms, distance poles
    static constexpr U Groups = 512;
    struct PhaseParams {
        int pad, guard, axis, order;
        int phase, bounce, last;
    };

    Kernels cut{};
    Detector phaseDetector{};
    // Additional requested planes, independent of the receiver's own
    // dependencies. Diagnostics need both axes; the camera needs neither.
    enum DirectionOutput { Camera = 0, Vertical = 4, All = 6 };
    DirectionOutput directionOutput = All;
    Buf phaseMoments{}, nextMoments{};
    ID phaseLayout{}, extract16{}, extract32{}, repack{}, inject{}, regular{}, lite{}, fine{}, stagger{};

    static bool isPhase(const string &m) {
        return m == "phase" || m == "phase-flat" || m == "phase-lite" || m == "phase-fine";
    }
    static bool isOptical(const string &m) { return isBeam(m) || isPhase(m); }

    void setupFixed(const std::vector<string> &methods) {
        std::vector<string> other;
        for (const auto &m : methods)
            if (!isPhase(m))
                other.push_back(m);
        bool enabled = other.size() != methods.size();
        // Our root is 64px; the 128px slab is free even during FALL.
        if (enabled)
            rootScratchBytes = PhaseLimit * Values * 8;
        BeamPipelines::setupFixed(other, enabled);
        if (!enabled)
            return;
        setupEdges();
        cut = packed;
        cut.leaf = kernel("phase-leaf", {R, RW, R, R}, 24);
        cut.tileX = kernel("phase-tile", {R, RW, R, R}, 24);
        cut.receive = kernel("phase-receive", {R, R, RW, R, R, R}, 24);
        phaseDetector = tiled;
        phaseDetector.classify = kernel("phase-classify", {R, W, R, W}, 8);
        phaseMoments = levels[7];
        // The two adjoint buffers are dead between the last FALL and
        // diffuse(). Use them as the dose and arrival banks respectively.
        nextMoments = ping[1];
        if (nextMoments.bytes < PhaseLimit * (Values + 8 * 4) * 16 || ping[0].bytes < 6 * G * 16)
            throw std::runtime_error("Phase scratch exceeds the adjoint allocation");
        phaseLayout = kernel("phase-layout", {R, R, W, RW, R}, sizeof(Parameters));
        extract16 = kernel("phase-extract16", {RW, R, R, R, R, R, W}, sizeof(PhaseParams));
        extract32 = kernel("phase-extract32", {RW, R, R, R, R, R, W}, sizeof(PhaseParams));
        repack = kernel("phase-repack", {RW, R, RW, W}, sizeof(PhaseParams));
        inject = kernel("phase-resolve", {RW, R, R, RW}, sizeof(PhaseParams));
        for (const auto &m : methods) {
            if (!isPhase(m))
                continue;
            ID &id = m == "phase-lite" ? lite : m == "phase-fine" ? fine : regular;
            if (!id)
                id = kernel(m == "phase-lite" ? "phase-lite" : m == "phase-fine" ? "phase-fine" : "phase-normal",
                            {RW, R, R, R, RW, RW, R}, sizeof(PhaseParams));
        }
        if (fine)
            stagger = kernel("phase-stagger", {R, R, RW, R, R}, 28);
    }

    void runFixed(const string &method) {
        if (!isPhase(method))
            return BeamPipelines::runFixed(method);
        raster();
        Parameters layout{pad, guard, 0, 0, int(method == "phase-flat") | directionOutput, 0, 0, 0};
        pass("Phase.Boundaries", [&] {
            CR(api.FillBuffer(c, edgeBank.resource, 0, sizeof(U), 0));
            dispatch(phaseLayout, {grid, interfaces, map, edgeBank, scene}, layout,
                     ceildiv((320 + 2 * pad) * (180 + 2 * pad), 128));
        });
        mark("surface");
        const bool fast = method == "phase-lite", quality = method == "phase-fine";
        PhaseParams pc{pad, guard, 0, 0, 0, 0, 0};
        Kernels hierarchy = cut;
        hierarchy.tapSpan = fast ? 16 : 32;
        if (quality)
            hierarchy.stagger = stagger;
        transport(hierarchy, 8, {6, 6, 6, 6}, [&](int axis, int order, int phase, Buf adjoint) {
            pc.axis = axis;
            pc.order = order;
            pc.phase = phase;
            dispatch(fast ? extract16 : extract32,
                     {edgeBank, grid, sources, interfaces, adjoint, cones, phaseMoments},
                     pc, Groups, 4);
        });

        const U stripsPerBand = fast ? 8 : quality ? 32 : 16;
        const int events = quality ? 3 : 2;
        // The hierarchy no longer needs ping[0]. Reuse it for deterministic
        // integer accumulation, then expose the field to diffuse returns.
        pass("Phase.Strips", [&] {
            CR(api.FillBuffer(c, ping[0].resource, 0, 6 * pitch() * 16, 0));
            for (pc.bounce = 0; pc.bounce < events; ++pc.bounce) {
                dispatch(repack, {edgeBank, grid, nextMoments, phaseMoments}, pc, Groups, Values / 128);
                pc.last = int(pc.bounce + 1 == events);
                dispatch(fast ? lite : quality ? fine : regular,
                         {edgeBank, grid, map, phaseMoments, nextMoments, ping[0], interfaces},
                         pc, Groups, 8 * 4 * stripsPerBand / 64, 2);
                mark(pc.bounce == 0 ? "strips" : pc.bounce == 1 ? "second" : "third");
            }
            dispatch(inject, {edgeBank, grid, ping[0], field}, pc, ceildiv(pitch(), 128));
        });
        mark("deposit");
        diffuse(prepass, columns, 16, 16);
        detect(phaseDetector, 48);
    }
};
