#pragma once
// Minimal offscreen owner for the existing Compute ABI. No Present.
#include <SDL.h>
#include "CelesteRender.h"
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numeric>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace fs = std::filesystem;
using U = uint32_t;
using ID = CR_Handle;
using Buf = CR_Binding;
using std::string;
extern "C" CR_Result FNA3DCALL LabTimestamp(CR_Context *, int);
extern "C" void FNA3DCALL LabClockRelease(CR_Context *);
constexpr U P = 320 * 180, N = 512 * 372, G = N;
constexpr U SceneBytes = 4 * (4 * P + 2 * G + 16);
constexpr U FieldBytes = 16 * (2 * P + 11 * N), CaptureBytes = FieldBytes;
constexpr U R = CR_STORAGE_BUFFER_READ, W = CR_STORAGE_BUFFER_WRITE, RW = CR_STORAGE_BUFFER_RW;
constexpr U ceildiv(U a, U b) {
    return (a + b - 1) / b;
}

void check(CR_Result value, const char *name) {
    if (value != CR_OK)
        throw std::runtime_error(string(name) + " failed: " + std::to_string(value));
}
#define CR(x) check((x), #x)
std::vector<U> load(const fs::path &path, U count = 0) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    const auto length = file.tellg();
    if (!file || length <= 0 || length > 64 * 1024 * 1024 || int64_t(length) % 4 || (count && length != count))
        throw std::runtime_error("Invalid input " + path.string());
    std::vector<U> data(size_t(length) / 4);
    file.seekg(0);
    if (!file.read(reinterpret_cast<char *>(data.data()), length))
        throw std::runtime_error("Read " + path.string());
    return data;
}
struct Device {
    CR_ComputeAPI api{};
    CR_Context *c{};
    std::vector<ID> owned;
    explicit Device(FNA3D_Device *device) {
        CR(CR_GetInterface(device, CR_COMPUTE_ABI, sizeof(api), &api));
        c = api.context;
    }
    ~Device() {
        for (ID id : owned)
            api.Release(c, id);
    }
    Buf buffer(U size, U kind = CR_BUFFER_STORAGE) {
        ID id;
        CR(api.CreateBuffer(c, kind, size, &id));
        owned.push_back(id);
        return {id, 0, size};
    }
    ID kernel(string name, std::initializer_list<U> types, U push) {
        auto binary = load("kernels/" + name + ".spv");
        std::vector<CR_Layout> slots;
        for (auto kind : types)
            slots.push_back({U(slots.size()), kind, 0});
        CR_KernelDesc desc{binary.data(), U(binary.size() * 4), "main", slots.data(), U(slots.size()), push};
        ID id;
        CR(api.CreateKernel(c, &desc, &id));
        owned.push_back(id);
        return id;
    }
    template <class T>
    void dispatch(ID id, std::initializer_list<Buf> bufs, const T &pc, U x, U y = 1, U z = 1) {
        CR_Dispatch call{id, {x, y, z}, U(bufs.size()), bufs.begin(), &pc, sizeof(T)};
        auto result = api.Dispatch(c, &call);
        if (result != CR_OK) {
            std::cerr << "kernel " << id << ", slots " << bufs.size() << ", push " << sizeof(pc) << ", grid "
                      << x << "x" << y << "x" << z << "\n";
            check(result, "Dispatch");
        }
    }
    template <class F> void pass(const char *name, F &&jobs) {
        CR(api.BeginPass(c, name));
        try {
            jobs();
        } catch (...) {
            api.EndPass(c);
            throw;
        }
        CR(api.EndPass(c));
    }
    void finish() {
        ID ticket{};
        CR(api.Submit(c, &ticket));
        CR(api.Wait(c, ticket, UINT64_C(10000000000)));
        CR(api.Release(c, ticket));
    }
};
