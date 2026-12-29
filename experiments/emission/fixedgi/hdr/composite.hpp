#pragma once
#include <cmath>

// This is a display pass, not a second light solve. Read the unmodified
// detector and angular field on the same device before either is read back.
struct CameraPipelines : PhasePipelines {
    using PhasePipelines::PhasePipelines;

    struct DisplayParams {
        U guard;
        float strength;
    };
    Buf camera{}, lighting{}, layers{}, display{}, displayRead{};
    ID expose{}, concentrate{}, resolve{};
    float strength{};

    void setupDisplay(const std::vector<string> &methods, float focus) {
        if (!std::isfinite(focus) || focus < 0 || focus > 2.5f)
            throw std::runtime_error("HDR focus must be in [0, 2.5]");
        for (const auto &method : methods)
            if (!isOptical(method))
                throw std::runtime_error("HDR display requires a Beam or Phase optical field");
        strength = focus;
        camera = buffer(48 * P);
        lighting = buffer(48 * P);
        layers = buffer(64 * P);
        display = buffer(32 * P);
        displayRead = buffer(display.bytes, CR_BUFFER_READBACK);
        expose = kernel("hdr-light", {R, R, W}, sizeof(DisplayParams));
        concentrate = kernel("hdr-scatter", {R, R, W}, sizeof(DisplayParams));
        resolve = kernel("hdr-compose", {R, R, R, W}, sizeof(DisplayParams));
    }

    void uploadDisplay(const fs::path &file) {
        auto data = load(file, camera.bytes);
        for (U i = 0; i < P; ++i) {
            U coords = data[12 * i + 1];
            if ((coords & 0xffffu) >= P || (coords >> 16) >= P)
                throw std::runtime_error("Camera coordinate outside the native view");
        }
        pass("Camera.Upload", [&] {
            CR(api.UploadBuffer(c, camera.resource, 0, camera.bytes, data.data()));
        });
        finish();
    }

    void compose() {
        DisplayParams params{U(guard), strength};
        pass("Camera.LinearHDR", [&] {
            dispatch(expose, {camera, field, lighting}, params, 20, 23);
            dispatch(concentrate, {camera, lighting, layers}, params, 20, 23);
            dispatch(resolve, {camera, lighting, layers, display}, params, 20, 23);
        });
        mark("hdr");
    }

    void saveDisplay(const fs::path &file) {
        const void *p = nullptr;
        CR(api.MapReadback(c, displayRead.resource, &p));
        std::ofstream stream(file, std::ios::binary);
        stream.write(static_cast<const char *>(p), display.bytes);
        stream.close();
        CR(api.UnmapReadback(c, displayRead.resource));
        if (!stream)
            throw std::runtime_error("Failed to write HDR view");
    }
};
