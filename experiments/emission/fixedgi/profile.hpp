#pragma once
#include "device.hpp"

extern "C" CR_Result FNA3DCALL FixedSpans(CR_Context *, int, double *);

// Buffers are sized for the largest supported guard. Slabs are overwritten
// in spectral order, so temporary memory is independent of material count.
struct Profile : Device {
    Buf scene = buffer(SceneBytes), taps = buffer(4096 * 48), field = buffer(FieldBytes);
    Buf readback = buffer(CaptureBytes, CR_BUFFER_READBACK);
    Buf levels[8]{}, ping[2]{};
    U rootScratchBytes = 0;
    int pad = 64, guard = 64, model = 0, origin[2]{};
    U count = 0;
    U w() const { return 320 + 2 * guard; }
    U h() const { return 180 + 2 * guard; }
    U pitch() const { return w() * h(); }
    static U records(int width, int rows, int phase, int n) {
        return ((width + (phase & (n - 1)) + n - 1) / n) * (2 * n + 1) * (rows + 1);
    }
    using Device::Device;
    void allocateHierarchy() {
        U need[2] = {512 * 8 * 4 * 4 * 16 * 2, 8 * N * 3 * 16};
        for (int i = 0; i < 8; i++) {
            int n = 1 << i;
            U size = std::max(records(512, 372, 511, n), records(372, 512, 511, n));
            U bytes = (size * 9 + 3) / 4 * 16;
            levels[i] = buffer(i == 7 ? std::max(bytes, rootScratchBytes) : bytes);
            need[i & 1] = std::max(need[i & 1], size * (i < 3 ? 64u : 16u));
        }
        ping[0] = buffer(need[0]);
        ping[1] = buffer(need[1]);
    }
    ~Profile() { LabClockRelease(c); }
    void upload(const fs::path &path, const string &tag, int x, int y) {
        if (pad < 0 || pad > 96 || guard < 0 || guard > pad || guard % 4 || count > 4096 || model < 0 ||
            model > 2)
            throw std::runtime_error("Invalid capture metadata");
        origin[0] = x - pad;
        origin[1] = y - pad;
        auto data = load(path / (tag + ".scene"), SceneBytes);
        auto commands = count ? load(path / (tag + ".taps"), count * 48) : std::vector<U>();
        commands.resize(4096 * 12, 0u);
        pass("Fixed.Upload", [&] {
            CR(api.UploadBuffer(c, scene.resource, 0, scene.bytes, data.data()));
            CR(api.UploadBuffer(c, taps.resource, 0, taps.bytes, commands.data()));
        });
        finish();
    }
    bool measuring = false;
    const char *names[24]{};
    int stamps = 0;
    void mark(const char *label) {
        if (!measuring)
            return;
        if (stamps >= 23)
            throw std::runtime_error("Too many timestamp ranges");
        names[stamps] = label;
        CR(LabTimestamp(c, ++stamps));
    }
    void start() {
        measuring = true;
        stamps = 0;
        CR(LabTimestamp(c, 0));
    }
};
