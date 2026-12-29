// Fixed secondary grid: pad is the available geometry; guard is the domain
// of the incident and diffuse fields. No pass count depends on a scene flag.
struct Fixed : Profile {
    using Profile::Profile;
    ID project{};
    Buf interfaces{};
    ID prepass{}, columns{}, spread{};
    ID classify{}, scan{}, shade{}, fit{}, scale{}, splat{}, catalog{}, angular{};
    struct Kernels {
        ID leaf, rise, terminal, narrow, expand, fall, receive;
        ID tileX{};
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
    void setupFixed(const std::vector<string> &methods) {
        project = kernel("interface", {R, R, RW}, 16);
        interfaces = buffer(16 + (G + 2 * 256 * 512) * 4);
        classify = kernel("classify", {R, W, R, W}, 4);
        scan = kernel("line", {R, R, W}, 16);
        shade = kernel("receiver", {R, R, RW, R, R}, 16);
        prepass = kernel("prepare", {R, R, W}, 16);
        columns = kernel("columns", {R, RW, RW, RW}, 16);
        spread = kernel("footprint", {R, RW, RW}, 4);
        auto words = load("kernels/angles.dat");
        directions = buffer(U(words.size() * 4));
        hits = buffer(96 * P * 4);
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
        sources = buffer(G * 63 * 4);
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
                if (projected)
                    CR(api.UploadBuffer(c, sources.resource, 0, U(power.size() * 4), power.data()));
            });
            finish();
        }
    }
    void raster() {
        U p[] = {count, 4096, 0, 0};
        pass("Fixed.Import", [&] {
            if (!native || !projected)
                CR(api.FillBuffer(c, sources.resource, 0, sources.bytes, 0));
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
        pass("Fixed.Aperture", [&] {
            for (int n = 1024; n >= 1; n >>= 1)
                dispatch(angular, {grid, cones}, n, ceildiv(2 * n + 1, 128), 9);
        });
        mark("cones");
    }
    void transport(const Kernels &kerns, int threshold, const std::array<int, 4> &levelsByOrder) {
        for (int axis = 0; axis < 2; axis++)
            for (int order = 0; order < 4; order++) {
                // The first order produces transmission for every later order.
                int level = levelsByOrder[order];
                int size = (axis ? 180 : 320) + 2 * pad, rows = (axis ? 320 : 180) + 2 * pad;
                bool tiled = kerns.tileX && axis == 0 && size % 16 == 0;
                int p[] = {axis, 1, origin[axis] & 511, order, pad, guard};
                auto groups = [&]() { return ceildiv(records(size, rows, 511, p[1]), 128); };
                pass("Fixed.Hierarchy", [&] {
                    dispatch(tiled ? kerns.tileX : kerns.leaf, {grid, levels[0], sources}, p, groups());
                    for (int k = 1; k <= level; k++) {
                        p[1] = 1 << k;
                        dispatch(kerns.rise, {levels[k - 1], levels[k], grid}, p, groups());
                    }
                    dispatch(kerns.terminal,
                             {levels[level], ping[(level + 1) & 1], ping[level & 1], cones, grid}, p,
                             ceildiv((2 * p[1] + 1) * (rows + 1), 128));
                    for (int k = level - 1; k >= 0; k--) {
                        p[1] = 1 << k;
                        ID down = p[1] >= threshold       ? kerns.narrow
                                  : p[1] * 2 == threshold ? kerns.expand
                                                          : kerns.fall;
                        dispatch(down, {levels[k], ping[(k + 1) & 1], ping[k & 1], cones, grid}, p, groups());
                    }
                    dispatch(kerns.receive, {grid, ping[0], field, cones, sources}, p, ceildiv(pitch(), 128));
                });
            }
        mark("direct");
    }
    void diffuse() {
        constexpr int step = 16;
        for (int stage = 1; stage <= 3; stage++)
            pass("Fixed.Response", [&] {
                int width = int(w());
                int pc[] = {0, stage, 0, guard};
                dispatch(prepass, {grid, field, ping[0]}, pc, ceildiv(pitch(), 128));
                for (int i = 0; i < width; i += step) {
                    pc[0] = i;
                    dispatch(columns, {grid, field, ping[0], ping[1]}, pc, ceildiv(w(), 32 - step), 1, 8);
                }
                pc[0] = width;
                dispatch(columns, {grid, field, ping[0], ping[1]}, pc, ceildiv(pitch(), 128));
            });
        mark("returns");
    }
    void receiver(U dirs, bool smooth) {
        U index = dirs == 48 ? 0 : dirs == 64 ? 48 : 112;
        U line[] = {dirs, 0, U(guard), index};
        pass("Fixed.Periods", [&] {
            dispatch(classify, {grid, ping[0], scene, ping[1]}, model, ceildiv(G, 128));
            dispatch(scan, {ping[0], directions, hits}, line, w(), dirs);
        });
        mark("line");
        U constants[] = {dirs, 0, index, U(guard)};
        pass("Fixed.Receiver",
             [&] { dispatch(shade, {ping[1], grid, field, directions, hits}, constants, 20, 23); });
        mark("shade");
        pass("Fixed.Refraction", [&] {
            for (int phase = smooth ? 0 : -1; phase < (smooth ? 4 : 0); phase++)
                for (int sign : {1, -1}) {
                    int params[] = {sign, guard, origin[1] + pad, phase};
                    dispatch(project, {grid, interfaces, field}, params, w());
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
        diffuse();
        receiver(quality ? 96 : small ? 48 : 64, quality);
    }
};
