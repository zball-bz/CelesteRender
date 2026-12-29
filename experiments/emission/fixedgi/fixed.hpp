#include <functional>

// Fixed secondary grid: pad is the available geometry; guard is the domain
// of the incident and diffuse fields. No pass count depends on a scene flag.
struct Fixed : Profile {
    using Profile::Profile;
    struct Detector {
        ID classify{}, scan{}, shade{}, project{};
        bool padded{};
    };
    Detector detector{};
    Buf interfaces{};
    ID prepass{}, columns{}, spread{};
    ID fit{}, scale{}, splat{}, catalog{}, angular{};
    struct Kernels {
        ID leaf, rise, terminal, narrow, expand, fall, receive;
        ID tileX{};
        bool nativeAtlas{};
        ID stagger{};
        int tapSpan = 16;
    };
    Kernels baseline{}, packed{};
    Buf directions{}, hits{}, basis{}, coeff{}, sources{}, grid{}, cones{};
    bool native = false, projected = false;

    Kernels hierarchy(const string &prefix) {
        return {
            kernel(prefix + "leaf", {R, RW, R}, 24),           kernel(prefix + "rise", {R, RW, R}, 24),
            kernel(prefix + "terminal", {R, R, RW, R, R}, 24), kernel(prefix + "narrow", {R, R, W, R, R}, 24),
            kernel(prefix + "expand", {R, R, W, R, R}, 24),    kernel(prefix + "fall", {R, R, W, R, R}, 24),
            kernel(prefix + "receive", {R, R, RW, R, R}, 24),
        };
    }
    Detector makeDetector(bool padded) {
        string prefix = padded ? "igpu-" : "";
        return {kernel(prefix + "classify", {R, W, R, W}, padded ? 8 : 4),
                kernel(prefix + "line", {R, R, W}, 16),
                kernel(prefix + "receiver", {R, R, RW, R, R}, 16),
                kernel(prefix + "interface", {R, R, RW}, 16), padded};
    }
    void setupFixed(const std::vector<string> &methods, bool originalDetector) {
        if (!methods.empty())
            allocateHierarchy();
        if (originalDetector)
            detector = makeDetector(false);
        interfaces = buffer(16 + (G + 2 * 256 * 512) * 4);
        prepass = kernel("prepare", {R, R, W}, 16);
        columns = kernel("columns", {R, RW, RW, RW}, 16);
        spread = kernel("footprint", {R, RW, RW}, 4);
        auto words = load("kernels/angles.dat");
        directions = buffer(U(words.size() * 4));
        hits = buffer((methods.empty() ? 48 : 96) * P * 4);
        fit = kernel("import-fit", {R, R, RW, RW, R}, 16);
        scale = kernel("import-scale", {R, R, RW, RW, R}, 16);
        splat = kernel("import-splat", {R, R, RW, RW, R}, 16);
        catalog = kernel("catalog", {R, R, R, RW, W}, 16);
        angular = kernel("angular", {R, RW}, 4);
        for (const auto &m : methods) {
            if (m == "packed" || m == "balanced") {
                if (!packed.leaf) {
                    packed = hierarchy("packed-");
                    packed.tileX = kernel("packed-tile", {R, RW, R}, 24);
                }
            } else if (m == "material" || m == "quality" || m == "economy") {
                if (!baseline.leaf)
                    baseline = hierarchy("material-");
            } else {
                throw std::runtime_error("Unknown pipeline " + m);
            }
        }
        auto radial = load("kernels/spectrum.dat");
        basis = buffer(U(radial.size() * 4));
        coeff = buffer((4096 + 1) * 16);
        // 60 projected planes, 3 bound-emitter planes, then one presence
        // mask. Plane offsets and the native .angular file stay unchanged.
        sources = buffer((G * 63 + 1) * 4);
        grid = buffer(10 * 16 + G * 32);
        cones = buffer(9 * 6144 * 16);
        pass("Fixed.Tables", [&] {
            CR(api.UploadBuffer(c, basis.resource, 0, basis.bytes, radial.data()));
            CR(api.UploadBuffer(c, directions.resource, 0, directions.bytes, words.data()));
        });
        finish();
    }
    void prepareFrame(const fs::path &path, const string &tag) {
        auto surface = path / (tag + ".interface");
        auto data =
            fs::exists(surface) ? load(surface, interfaces.bytes) : std::vector<U>(interfaces.bytes / 4, 0u);
        pass("Fixed.InterfaceInput",
             [&] { CR(api.UploadBuffer(c, interfaces.resource, 0, interfaces.bytes, data.data())); });
        finish();
        auto file = path / (tag + ".material");
        native = fs::exists(file);
        projected = fs::exists(path / (tag + ".angular"));
        if (native) {
            if (count)
                throw std::runtime_error("Mixed native material and light commands");
            auto cells = load(file, grid.bytes);
            auto power = projected ? load(path / (tag + ".angular"), G * 60 * 4) : std::vector<U>();
            pass("Fixed.MaterialInput", [&] {
                CR(api.UploadBuffer(c, grid.resource, 0, grid.bytes, cells.data()));
                // Native files can contain arbitrary lobes. Never infer
                // absence from the command count or the previous frame.
                CR(api.FillBuffer(c, sources.resource, 63 * G * 4, 4, projected ? 31u : 0u));
                if (projected)
                    CR(api.UploadBuffer(c, sources.resource, 0, U(power.size() * 4), power.data()));
            });
            finish();
        }
    }
    void importMaterials(bool nativeAtlas = false) {
        U p[] = {count, 4096, 0, 0};
        pass("Fixed.Import", [&] {
            if (!native || !projected)
                CR(api.FillBuffer(c, sources.resource, 0, nativeAtlas ? G * 4 : sources.bytes, 0));
            if (native)
                return;
            dispatch(fit, {taps, basis, coeff, sources, scene}, p, 32);
            dispatch(scale, {taps, basis, coeff, sources, scene}, p, 1);
            dispatch(splat, {taps, basis, coeff, sources, scene}, p, 32);
            for (int stage = 0; stage < 2; stage++) {
                int settings[] = {model, stage, 0, 0};
                dispatch(catalog, {scene, coeff, sources, ping[0], grid}, settings, ceildiv(G, 128));
            }
            for (int axis = 0; axis < 2; axis++)
                dispatch(spread, {grid, sources, ping[0]}, axis, ceildiv(G, 128), 12);
        });
        mark("material");
    }
    void raster(bool nativeAtlas = false) {
        importMaterials(nativeAtlas);
        pass("Fixed.Aperture", [&] {
            for (int n = 1024; n >= 1; n >>= 1)
                dispatch(angular, {grid, cones}, n, ceildiv(2 * n + 1, 128), 9);
        });
        mark("cones");
    }
    using InterfaceTap = std::function<void(int axis, int order, int phase, Buf adjoint)>;
    void transport(const Kernels &kerns, int threshold, const std::array<int, 4> &levelsByOrder,
                   const InterfaceTap &tap = {}) {
        for (int axis = 0; axis < 2; axis++)
            for (int order = 0; order < 4; order++) {
                // The first order produces transmission for every later order.
                int level = levelsByOrder[order];
                int size = (axis ? 180 : 320) + 2 * pad, rows = (axis ? 320 : 180) + 2 * pad;
                bool tiled = kerns.tileX && axis == 0 && size % 16 == 0;
                int phase = origin[axis] & 511;
                // Only the leaf and receiver have n=1. No alignment bits
                // are needed there, so allow a shared zero atlas plane.
                int leafPhase = kerns.nativeAtlas ? (projected ? int(G) : 0) : phase;
                int p[] = {axis, 1, leafPhase, order, pad, guard};
                auto groups = [&]() { return ceildiv(records(size, rows, 511, p[1]), 128); };
                pass("Fixed.Hierarchy", [&] {
                    ID leaf = tiled ? kerns.tileX : kerns.leaf;
                    if (tap)
                        dispatch(leaf, {grid, levels[0], sources, interfaces}, p, groups());
                    else
                        dispatch(leaf, {grid, levels[0], sources}, p, groups());
                    p[2] = phase;
                    for (int k = 1; k <= level; k++) {
                        p[1] = 1 << k;
                        dispatch(kerns.rise, {levels[k - 1], levels[k], grid}, p, groups());
                    }
                    dispatch(kerns.terminal,
                             {levels[level], ping[(level + 1) & 1], ping[level & 1], cones, grid}, p,
                             ceildiv((2 * p[1] + 1) * (rows + 1), 128));
                    if (kerns.stagger) {
                        for (int pass = 0; pass < 2; ++pass) {
                            int pc[] = {axis, p[1], phase, order, pad, guard, pass};
                            dispatch(kerns.stagger,
                                     {levels[level], ping[(level + 1) & 1], ping[level & 1], cones, grid},
                                     pc, ceildiv(2 * p[1] * (rows + 1), 128));
                        }
                    }
                    for (int k = level - 1; k >= 0; k--) {
                        p[1] = 1 << k;
                        ID down = p[1] >= threshold       ? kerns.narrow
                                  : p[1] * 2 == threshold ? kerns.expand
                                                          : kerns.fall;
                        dispatch(down, {levels[k], ping[(k + 1) & 1], ping[k & 1], cones, grid}, p, groups());
                        if (tap && p[1] == kerns.tapSpan)
                            tap(axis, order, phase, ping[k & 1]);
                    }
                    p[2] = leafPhase;
                    if (tap)
                        dispatch(kerns.receive, {grid, ping[0], field, cones, sources, interfaces}, p,
                                 ceildiv(pitch(), 128));
                    else
                        dispatch(kerns.receive, {grid, ping[0], field, cones, sources}, p, ceildiv(pitch(), 128));
                });
            }
        mark("direct");
    }
    void diffuse(ID prepare, ID sweep, int step, int rows, ID coarse = 0, U lanes = 128) {
        for (int stage = 1; stage <= 3; stage++)
            pass("Fixed.Response", [&] {
                bool early = coarse && stage < 3;
                ID kernel = early ? coarse : sweep;
                int width = int(w());
                int pc[] = {0, stage, 0, guard};
                dispatch(prepare, {grid, field, ping[0]}, pc, ceildiv(pitch(), 128));
                for (int i = 0; i < width; i += step) {
                    pc[0] = i;
                    dispatch(kernel, {grid, field, ping[0], ping[1]}, pc, ceildiv(w(), rows), 1, 8);
                }
                pc[0] = width;
                dispatch(kernel, {grid, field, ping[0], ping[1]}, pc, ceildiv(pitch(), early ? 64 : lanes));
            });
        mark("returns");
    }
    void detect(const Detector &d, U dirs, Buf table = {}) {
        if (!table.resource)
            table = directions;
        U index = dirs <= 48 ? 0 : dirs == 64 ? 48 : 112;
        U line[] = {dirs, 0, U(guard), index};
        pass("Fixed.Periods", [&] {
            if (d.padded) {
                int pc[] = {model, guard};
                dispatch(d.classify, {grid, ping[0], scene, ping[1]}, pc, ceildiv(560 * 416, 128));
            } else {
                dispatch(d.classify, {grid, ping[0], scene, ping[1]}, model, ceildiv(G, 128));
            }
            dispatch(d.scan, {ping[0], table, hits}, line, w(), dirs);
        });
        mark("line");
        U constants[] = {dirs, 0, index, U(guard)};
        pass("Fixed.Receiver", [&] {
            dispatch(d.shade, {ping[1], grid, field, table, hits}, constants,
                     d.padded ? 5 : 20, d.padded ? 90 : 23);
        });
        mark("shade");
    }
    void receiver(const Detector &d, U dirs, bool smooth, Buf table = {}) {
        detect(d, dirs, table);
        pass("Fixed.Refraction", [&] {
            for (int phase = smooth ? 0 : -1; phase < (smooth ? 4 : 0); phase++)
                for (int sign : {1, -1}) {
                    int params[] = {sign, guard, origin[1] + pad, phase};
                    dispatch(d.project, {grid, interfaces, field}, params, w());
                }
        });
        mark("interface");
    }
    void runFixed(const string &m) {
        bool quality = m == "quality", small = m == "economy";
        raster();
        if (m == "balanced")
            transport(packed, 8, {6, 6, 5, 4});
        else {
            int n = quality ? 7 : small ? 5 : 6;
            transport(m == "packed" ? packed : baseline, small ? 4 : 8, {n, n, n, n});
        }
        diffuse(prepass, columns, 16, 16);
        receiver(detector, quality ? 96 : small ? 48 : 64, quality);
    }
};
