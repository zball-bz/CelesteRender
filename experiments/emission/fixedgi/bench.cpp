// Standalone offscreen material-field runner. The legacy DDA reference
// lives in the earlier lab; no reference shader is linked or dispatched.
#include "profile.hpp"
#include "fixed.hpp"
#include "igpu/pipeline.hpp"
#include "beam/pipeline.hpp"
#include "hdr/composite.hpp"
#include <thread>

struct Lab : CameraPipelines {
    using CameraPipelines::CameraPipelines;

    void solve(const string &m, bool timing) {
        if (timing)
            start();
        runFixed(m);
        if (display.resource)
            compose();
        measuring = false;
    }
    void test(const string &tag, const std::vector<string> &methods, int repeats, std::ostream &out,
              bool pace60) {
        if (!repeats)
            return;
        std::mt19937 rng(5133);
        auto order = methods;
        using Clock = std::chrono::steady_clock;
        constexpr auto period = std::chrono::duration_cast<Clock::duration>(std::chrono::nanoseconds(16666667));
        auto due = Clock::now(), previous = due;
        for (int r = -3; r < repeats; r++) {
            std::shuffle(order.begin(), order.end(), rng);
            for (auto &m : order) {
                // Pace individual submissions on this thread, outside both
                // the GPU interval and the host solve/finish measurement.
                if (pace60)
                    std::this_thread::sleep_until(due);
                auto startTime = Clock::now();
                if (pace60) {
                    due += period;
                    if (due < startTime)
                        due = startTime + period;
                }
                solve(m, true);
                finish();
                using Milliseconds = std::chrono::duration<double, std::milli>;
                double ms = Milliseconds(Clock::now() - startTime).count();
                double gap = Milliseconds(startTime - previous).count();
                previous = startTime;
                double spans[24]{};
                CR(FixedSpans(c, stamps, spans));
                if (r < 0)
                    continue;
                auto write = [&](const char *part, double time) {
                    out << tag << ',' << m << ',' << part << ',' << r << ',' << time << ',' << ms;
                    if (pace60)
                        out << ',' << gap;
                    out << '\n';
                };
                double total = 0;
                for (int i = 0; i < stamps; i++) {
                    total += spans[i];
                    write(names[i], spans[i]);
                }
                if (!(total > 0) || total > ms + .1)
                    throw std::runtime_error("Invalid timer ordering");
                write("full", total);
            }
        }
        out.flush();
    }
    void save(const string &method, const fs::path &file, bool compact) {
        solve(method, false);
        U bytes = (2 * P + 11 * pitch()) * 16;
        pass("Read", [&] {
            CR(api.CopyBuffer(c, field.resource, 0, readback.resource, 0, bytes));
            if (isBeam(method))
                CR(api.CopyBuffer(c, edgeBank.resource, 0, edgeCount.resource, 0, edgeCount.bytes));
            if (display.resource)
                CR(api.CopyBuffer(c, display.resource, 0, displayRead.resource, 0, display.bytes));
        });
        finish();
        if (isBeam(method))
            checkEdges();
        if (display.resource)
            saveDisplay(file.string() + ".hdr");
        const void *raw = nullptr;
        CR(api.MapReadback(c, readback.resource, &raw));
        std::ofstream stream(file, std::ios::binary);
        if (!compact)
            stream.write(static_cast<const char *>(raw), bytes);
        else {
            stream.write(static_cast<const char *>(raw), 8 * P * sizeof(float));
            if (model == 2) {
                auto a = static_cast<const float *>(raw) + 8 * P;
                std::vector<float> flux(5 * pitch());
                for (U j = 0; j < 2; j++)
                    for (U i = 0; i < pitch(); i++) {
                        const float *D = a + 4 * ((4 - j) * pitch() + i);
                        const float *B = a + 4 * ((9 - j) * pitch() + i);
                        flux[j * pitch() + i] =
                            .21f * (D[0] + B[0]) + .72f * (D[1] + B[1]) + .07f * (D[2] + B[2]);
                    }
                for (U i = 0; i < pitch(); i++) {
                    flux[2 * pitch() + i] = a[4 * i + 3] + a[4 * (5 * pitch() + i) + 3];
                    flux[3 * pitch() + i] = a[4 * (10 * pitch() + i)];
                    flux[4 * pitch() + i] = a[4 * (10 * pitch() + i) + 1];
                }
                stream.write(reinterpret_cast<const char *>(flux.data()), flux.size() * 4);
            }
        }
        stream.close();
        CR(api.UnmapReadback(c, readback.resource));
        if (!stream)
            throw std::runtime_error("Write failed " + file.string());
    }

    void process(const fs::path &path, bool compact, bool pace60, bool hdr, float focus) {
        std::ifstream jobs(path / "jobs.txt");
        std::ofstream timing(path / "timing.csv");
        int repeats;
        if (!(jobs >> repeats) || repeats < 0 || repeats > 12000)
            throw std::runtime_error("Bad repeat count");
        string line, tag;
        std::getline(jobs, line);
        std::istringstream list(line);
        std::vector<string> methods;
        while (list >> tag)
            methods.push_back(tag);
        if (methods.empty())
            throw std::runtime_error("No variants");
        setupFixed(methods);
        if (hdr)
            setupDisplay(methods, focus);
        timing << "key,method,part,iteration,ms,host" << (pace60 ? ",gap_ms" : "") << '\n';
        int x, y;
        while (jobs >> tag >> model >> x >> y >> pad >> guard >> count) {
            if (tag.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != string::npos)
                throw std::runtime_error("Bad input id");
            upload(path, tag, x, y);
            prepareFrame(path, tag);
            if (hdr)
                uploadDisplay(path / (tag + ".camera"));
            test(tag, methods, repeats, timing, pace60);
            for (const auto &m : methods)
                save(m, path / (tag + "-" + m + ".bin"), compact);
            std::cout << tag << std::endl;
        }
        if (!jobs.eof() || !timing)
            throw std::runtime_error("Incomplete jobs");
    }
};
int main(int argc, char **argv) {
    if (argc < 2)
        return 2;
    bool compact = false, pace60 = false, hdr = false;
    float focus = 0;
    for (int i = 2; i < argc; ++i) {
        if (!compact && string(argv[i]) == "--motion")
            compact = true;
        else if (!pace60 && string(argv[i]) == "--pace-60")
            pace60 = true;
        else if (!hdr && string(argv[i]) == "--hdr" && i + 1 < argc) {
            std::istringstream value(argv[++i]);
            if (!(value >> focus) || !value.eof())
                return 2;
            hdr = true;
        } else
            return 2;
    }
    SDL_SetMainReady();
    SDL_SetHintWithPriority("FNA3D_FORCE_DRIVER", "Vulkan", SDL_HINT_OVERRIDE);
    SDL_SetHintWithPriority("FNA3D_VULKAN_PIPELINE_CACHE_FILE_NAME", "kernels/bench.bin", SDL_HINT_OVERRIDE);
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        std::cerr << "SDL video initialization: " << SDL_GetError() << '\n';
        return 1;
    }
    SDL_Window *window = SDL_CreateWindow("Material GI bench", 0, 0, 80, 64,
                                          SDL_WINDOW_HIDDEN | FNA3D_PrepareWindowAttributes());
    FNA3D_PresentationParameters pp{};
    pp.backBufferWidth = 80;
    pp.backBufferHeight = 64;
    pp.deviceWindowHandle = window;
    pp.presentationInterval = FNA3D_PRESENTINTERVAL_IMMEDIATE;
    pp.renderTargetUsage = FNA3D_RENDERTARGETUSAGE_PRESERVECONTENTS;
    auto *device = window ? FNA3D_CreateDevice(&pp, 0) : nullptr;
    int status = 0;
    try {
        if (!device)
            throw std::runtime_error(string("Could not open FNA3D Vulkan: ") + SDL_GetError());
        Lab bench(device);
        bench.process(argv[1], compact, pace60, hdr, focus);
    } catch (const std::exception &e) {
        std::cerr << e.what() << '\n';
        status = 1;
    }
    if (device)
        FNA3D_DestroyDevice(device);
    if (window)
        SDL_DestroyWindow(window);
    SDL_Quit();
    return status;
}
