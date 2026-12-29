// Offscreen reference baker. No installation, viewport, Present or game data dependency.
#include <SDL.h>
#include "CelesteRender.h"
#include <array>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace fs = std::filesystem;
using Words = std::vector<uint32_t>;
constexpr uint32_t W = 320, H = 180;
constexpr uint32_t MaxTaps = 4096, TapBytes = 3 * 16;
#ifdef CR_FLATLIGHT
// Screen materials, two world grids, then four lighting vectors. A smaller
// guard inside the captured halo also participates in every diffuse return.
constexpr uint32_t Pad = 64, Guard = 40;
static_assert(Guard <= Pad);
constexpr uint32_t SolveW = W + 2 * Guard, SolveH = H + 2 * Guard;
constexpr uint32_t SceneBytes = 4 * (4 * W * H + 2 * (W + 2 * Pad) * (H + 2 * Pad) + 16);
constexpr uint32_t FieldBytes = (2 * W * H + 14 * SolveW * SolveH) * 16;
constexpr std::array<const char *, 5> TransportPasses = {
    "FlatLight.Incident", "FlatLight.FirstReturn", "FlatLight.SecondReturn",
    "FlatLight.ThirdReturn", "FlatLight.Receivers"};
#elif defined(CR_CORE8A)
// Old scenes are a prefix. The optional depth extension contains the profile,
// one vec4 of geometry per pixel and a per-job array of source heights.
constexpr uint32_t FlatBytes = 7 * W * H * 4, ProfileBytes = 16 * 4;
constexpr uint32_t DepthBytes = FlatBytes + ProfileBytes + W * H * 16;
constexpr uint32_t SceneBytes = DepthBytes + MaxTaps * 4, FieldBytes = 12 * W * H * 16;
constexpr std::array<const char *, 4> TransportPasses = {
    "Core8A.Project", "Core8A.Apertures", "Core8A.Direct", "Core8A.OneBounce"};
#else
constexpr uint32_t SceneBytes = 3 * W * H * 4, FieldBytes = 7 * W * H * 16;
constexpr std::array<const char *, 2> TransportPasses = {"Emission.Direct", "Emission.OneBounce"};
#endif
constexpr uint32_t SurfaceBytes = W * H * 16, PixelBytes = W * H * 4;
constexpr uint32_t DisplayBytes = 2 * SurfaceBytes + PixelBytes;
struct Constants {
    uint32_t count, passIndex, angles, limit;
};
struct Display {
    uint32_t passIndex;
    float ambient, visible, power, bounce, bloom, relief;
    uint32_t view;
};
static_assert(sizeof(Constants) == 16);
static_assert(sizeof(Display) == 32);

static void check(CR_Result r, const char *what) {
    if (r != CR_OK)
        throw std::runtime_error(std::string(what) + " reported " + std::to_string(r));
}
#define CR(x) check((x), #x)

static Words readWords(const fs::path &file, uint32_t expected = 0) {
    std::ifstream in(file, std::ios::binary | std::ios::ate);
    auto bytes = in.tellg();
    if (!in || bytes <= 0 || bytes > 16000000 || int64_t(bytes) % 4 ||
        (expected && uint64_t(bytes) != expected))
        throw std::runtime_error("Bad input: " + file.string());
    Words words(size_t(bytes) / 4);
    if (!in.seekg(0).read(reinterpret_cast<char *>(words.data()), bytes))
        throw std::runtime_error("Cannot load " + file.string());
    return words;
}

struct Baker {
    CR_ComputeAPI api{};
    CR_Context *context = nullptr;
    CR_Handle program{}, scene{}, taps{}, fields{}, readback{};
    CR_Handle display{}, source{}, screen{};
#ifdef CR_CORE8A
    bool depthScene = false;
#endif

    Baker(FNA3D_Device *device, const fs::path &shader, const fs::path &resolve) {
        CR(CR_GetInterface(device, CR_COMPUTE_ABI, sizeof(api), &api));
        context = api.context;
        const auto spv = readWords(shader);
        const CR_Layout layout[] = {
            {0, CR_STORAGE_BUFFER_READ, 0}, {1, CR_STORAGE_BUFFER_READ, 0}, {2, CR_STORAGE_BUFFER_RW, 0}};
        CR_KernelDesc kernel = {spv.data(), uint32_t(spv.size() * 4), "main", layout, 3, sizeof(Constants)};
        CR(api.CreateKernel(context, &kernel, &program));
        CR(api.CreateBuffer(context, CR_BUFFER_STORAGE, SceneBytes, &scene));
        CR(api.CreateBuffer(context, CR_BUFFER_STORAGE, TapBytes * MaxTaps, &taps));
        CR(api.CreateBuffer(context, CR_BUFFER_STORAGE, FieldBytes, &fields));
        if (!resolve.empty()) {
            const auto code = readWords(resolve);
            const CR_Layout image[] = {{0, CR_STORAGE_BUFFER_READ, 0},
                                       {1, CR_STORAGE_BUFFER_READ, 0},
                                       {2, CR_STORAGE_BUFFER_READ, 0},
                                       {3, CR_STORAGE_BUFFER_RW, 0}};
            CR_KernelDesc finalPass = {code.data(),    uint32_t(code.size() * 4), "main", image, 4,
                                       sizeof(Display)};
            CR(api.CreateKernel(context, &finalPass, &display));
            CR(api.CreateBuffer(context, CR_BUFFER_STORAGE, SurfaceBytes, &source));
            CR(api.CreateBuffer(context, CR_BUFFER_STORAGE, DisplayBytes, &screen));
        }
        CR(api.CreateBuffer(context, CR_BUFFER_READBACK, display ? PixelBytes : FieldBytes, &readback));
    }
    ~Baker() {
        for (auto id : {display, source, screen, program, readback, fields, taps, scene})
            if (id)
                api.Release(context, id);
    }
    void load(const fs::path &file) {
#ifdef CR_CORE8A
        auto image = readWords(file);
        depthScene = image.size() * 4 == DepthBytes;
        if (!depthScene) {
            if (image.size() * 4 != FlatBytes)
                throw std::runtime_error("Invalid Core scene size");
            // Clear the header on a depth -> flat switch in the same batch.
            image.resize((FlatBytes + ProfileBytes) / 4, 0);
        } else if (image[FlatBytes / 4] != 0x3f800000u) {
            throw std::runtime_error("Unknown Core depth layout");
        }
#else
        const auto image = readWords(file, SceneBytes);
#endif
        CR(api.BeginPass(context, "Emission.Scene"));
        auto result = api.UploadBuffer(context, scene, 0, uint32_t(image.size() * 4), image.data());
        CR(api.EndPass(context));
        CR(result);
    }

    void resolve(const fs::path &input) {
        const auto pixels = readWords(input, SurfaceBytes + sizeof(Display));
        Display pc{};
        std::memcpy(&pc, pixels.data(), sizeof(pc));
        CR_Binding binding[] = {{scene, 0, SceneBytes},
                                {fields, 0, FieldBytes},
                                {source, 0, SurfaceBytes},
                                {screen, 0, DisplayBytes}};
        CR_Dispatch work = {display, {(W + 15) / 16, (H + 7) / 8, 1}, 4, binding, &pc, sizeof(pc)};
        CR(api.BeginPass(context, "Emission.BloomHorizontal"));
        pc.passIndex = 0;
        auto status = api.UploadBuffer(context, source, 0, SurfaceBytes, pixels.data() + sizeof(pc) / 4);
        if (status == CR_OK)
            status = api.Dispatch(context, &work);
        CR(api.EndPass(context));
        CR(status);
        CR(api.BeginPass(context, "Emission.Resolve"));
        pc.passIndex = 1;
        status = api.Dispatch(context, &work);
        if (status == CR_OK)
            status = api.CopyBuffer(context, screen, 2 * SurfaceBytes, readback, 0, PixelBytes);
        CR(api.EndPass(context));
        CR(status);
    }
    void bake(const fs::path &sourceFile, const fs::path &dest, uint32_t count) {
        // With no light sources bind one unused entry; a zero-byte SSBO is invalid.
        const uint32_t bytes = (count ? count : 1) * TapBytes;
        uint32_t fileBytes = bytes;
#ifdef CR_CORE8A
        if (depthScene) fileBytes += count * 4;
#endif
        const auto points = count ? readWords(sourceFile.string() + ".taps", fileBytes) : Words(TapBytes / 4);
#ifdef CR_FLATLIGHT
        Constants pc = {count, 0, 256, Guard};
#else
        Constants pc = {count, 0, 64, 44};
#endif
        CR_Binding binding[] = {{scene, 0, SceneBytes}, {taps, 0, bytes}, {fields, 0, FieldBytes}};
        CR_Dispatch work = {program, {(W + 15) / 16, (H + 7) / 8, 1}, 3, binding, &pc, sizeof(pc)};
#ifdef CR_FLATLIGHT
        work.groups[0] = (SolveW + 15) / 16;
        work.groups[1] = (SolveH + 7) / 8;
#endif
        for (pc.passIndex = 0; pc.passIndex < TransportPasses.size(); ++pc.passIndex) {
            CR(api.BeginPass(context, TransportPasses[pc.passIndex]));
            CR_Result status = CR_OK;
            if (pc.passIndex == 0)
                status = api.UploadBuffer(context, taps, 0, bytes, points.data());
#ifdef CR_CORE8A
            if (pc.passIndex == 0 && status == CR_OK && depthScene && count)
                status = api.UploadBuffer(context, scene, DepthBytes, count * 4, points.data() + bytes / 4);
#endif
            if (status == CR_OK)
                status = api.Dispatch(context, &work);
            if (status == CR_OK && !display && pc.passIndex + 1 == TransportPasses.size())
                status = api.CopyBuffer(context, fields, 0, readback, 0, FieldBytes);
            CR(api.EndPass(context));
            CR(status);
        }
        if (display)
            resolve(sourceFile.string() + ".display");
        CR_Handle ticket;
        CR(api.Submit(context, &ticket));
        CR(api.Wait(context, ticket, UINT64_C(10000000000)));
        const void *pixels = nullptr;
        CR(api.MapReadback(context, readback, &pixels));
        std::ofstream file(dest, std::ios::binary);
        file.write(static_cast<const char *>(pixels), display ? PixelBytes : FieldBytes);
        file.close();
        CR(api.UnmapReadback(context, readback));
        CR(api.Release(context, ticket));
        if (!file)
            throw std::runtime_error("Cannot write " + dest.string());
    }
    void process(const fs::path &input, const fs::path &output) {
        std::ifstream jobs(input / "jobs.txt");
        if (!jobs)
            throw std::runtime_error("Missing jobs.txt");
        fs::create_directories(output);
        std::string name, last, group;
        uint32_t count = 0, done = 0;
        while (jobs >> name) {
            if (!(jobs >> group >> count) || count > MaxTaps ||
                name.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos ||
                group.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos)
                throw std::runtime_error("Bad light job");
            if (name != last) {
                load(input / (name + ".scene"));
                last = name;
            }
            const auto id = name + "-" + group;
            bake(input / id, output / (id + (display ? ".rgba" : ".f32")), count);
            ++done;
        }
        if (!done || !jobs.eof())
            throw std::runtime_error("Incomplete job list");
        std::cout << "Vulkan: " << done << (display ? " resolved views, " : " linear bases, ")
                  << (TransportPasses.size() + (display ? 2 : 0)) * done << " compute passes\n";
    }
};

int main(int argc, char **argv) {
    if (argc != 4 && argc != 5) {
        std::cerr << "emission-bake transport.spv input-dir output-dir [resolve.spv]\n";
        return 2;
    }
    SDL_SetMainReady();
    SDL_SetHintWithPriority("FNA3D_FORCE_DRIVER", "Vulkan", SDL_HINT_OVERRIDE);
    SDL_SetHintWithPriority("FNA3D_VULKAN_PIPELINE_CACHE_FILE_NAME", "emission-cache.bin",
                            SDL_HINT_OVERRIDE);
    if (SDL_Init(SDL_INIT_VIDEO) != 0)
        return 1;
    FNA3D_PresentationParameters pp{};
    pp.backBufferWidth = 80;
    pp.backBufferHeight = 64;
    pp.presentationInterval = FNA3D_PRESENTINTERVAL_IMMEDIATE;
    pp.renderTargetUsage = FNA3D_RENDERTARGETUSAGE_PRESERVECONTENTS;
    auto *window =
        SDL_CreateWindow("Emission", 0, 0, 80, 64, SDL_WINDOW_HIDDEN | FNA3D_PrepareWindowAttributes());
    if (!window) {
        SDL_Quit();
        return 1;
    }
    pp.deviceWindowHandle = window;
    auto *device = FNA3D_CreateDevice(&pp, 0);
    int code = 0;
    try {
        if (!device)
            throw std::runtime_error("No Vulkan device");
        Baker baker(device, argv[1], argc == 5 ? argv[4] : "");
        baker.process(argv[2], argv[3]);
    } catch (const std::exception &e) {
        std::cerr << e.what() << '\n';
        code = 1;
    }
    if (device)
        FNA3D_DestroyDevice(device);
    SDL_DestroyWindow(window);
    SDL_Quit();
    return code;
}
