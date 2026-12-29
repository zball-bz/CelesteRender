// Standalone offscreen material-field runner. The legacy DDA reference
// lives in the earlier lab; no reference shader is linked or dispatched.
#include "profile.hpp"
#include "fixed.hpp"
#include "igpu/pipeline.hpp"

struct Lab : Pipelines {
    using Pipelines::Pipelines;

    void solve(const string &m, bool timing) {
        if (timing)
            start();
        runFixed(m);
        measuring = false;
    }
    void test(const string &tag, const std::vector<string> &methods, int repeats, std::ostream &out) {
        if (!repeats)
            return;
        std::mt19937 rng(5133);
        auto order = methods;
        for (int r = -3; r < repeats; r++) {
            std::shuffle(order.begin(), order.end(), rng);
            for (auto &m : order) {
                auto startTime = std::chrono::steady_clock::now();
                solve(m, true);
                finish();
                auto ms =
                    std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - startTime)
                        .count();
                double spans[24]{};
                CR(FixedSpans(c, stamps, spans));
                if (r < 0)
                    continue;
                double total = 0;
                for (int i = 0; i < stamps; i++) {
                    total += spans[i];
                    out << tag << ',' << m << ',' << names[i] << ',' << r << ',' << spans[i] << ',' << ms
                        << '\n';
                }
                if (!(total > 0) || total > ms + .1)
                    throw std::runtime_error("Invalid timer ordering");
                out << tag << ',' << m << ",full," << r << ',' << total << ',' << ms << '\n';
            }
        }
        out.flush();
    }
    void save(const string &method, const fs::path &file, bool compact) {
        solve(method, false);
        U bytes = (2 * P + 11 * pitch()) * 16;
        pass("Read", [&] { CR(api.CopyBuffer(c, field.resource, 0, readback.resource, 0, bytes)); });
        finish();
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

    void process(const fs::path &path, bool compact) {
        std::ifstream jobs(path / "jobs.txt");
        std::ofstream timing(path / "timing.csv");
        int repeats;
        if (!(jobs >> repeats) || repeats < 0 || repeats > 300)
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
        timing << "key,method,part,iteration,ms,host\n";
        int x, y;
        while (jobs >> tag >> model >> x >> y >> pad >> guard >> count) {
            if (tag.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != string::npos)
                throw std::runtime_error("Bad input id");
            upload(path, tag, x, y);
            prepareFrame(path, tag);
            test(tag, methods, repeats, timing);
            for (const auto &m : methods)
                save(m, path / (tag + "-" + m + ".bin"), compact);
            std::cout << tag << std::endl;
        }
        if (!jobs.eof() || !timing)
            throw std::runtime_error("Incomplete jobs");
    }
};
int main(int argc, char **argv) {
    if (argc != 2 && !(argc == 3 && string(argv[2]) == "--motion"))
        return 2;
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
        bench.process(argv[1], argc == 3);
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
