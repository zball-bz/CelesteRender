#include "optics.glsl"

// Gated by the same edge count as Beam. A slot names the unordered pair
// (lower-coordinate cell, higher-coordinate cell), not a water column.
layout(push_constant) uniform Settings {
    int pad, guard, axis, order;
    int phase, bounce, last;
} pc;
layout(std430, binding = 0) buffer EdgeBank {
    uint count, invalid;
    vec4 unused[128];
    uvec4 edge[];
} bank;
layout(std430, binding = 1) readonly buffer Grid {
    World world;
    Material cells[];
} grid;

const float PI = 3.14159265359;
const int TERMS = 5, BANDS = 4, ORDERS = 4, FANS = 8;
const int CAPACITY = 4096;
const float SCALE = 1048576.;
#define WIDTH (320 + 2 * pc.pad)
#define HEIGHT (180 + 2 * pc.pad)
// Refuse overflowing frames as a unit. The host reports the actual count.
#define ACTIVE (bank.count <= uint(CAPACITY) ? int(bank.count) : 0)

int address(ivec2 p) {
    return atGrid(p + (96 - pc.pad));
}
ivec2 lowerCell(uvec4 edge) {
    return ivec2(int(edge.w & 65535u), int(edge.w >> 16u));
}
ivec2 unit(int ax) {
    return ax == 0 ? ivec2(1, 0) : ivec2(0, 1);
}
int slot(int edge, int fan, int band) {
    return ((edge * FANS + fan) * BANDS + band) * TERMS * ORDERS;
}
int boundSlot(int base) {
    return CAPACITY * FANS * BANDS * TERMS * ORDERS + base / (TERMS * ORDERS);
}
// Each half-octant is indexed by unsigned slope t in [0,1]. Project
// onto the physical face: dPhi = L dx dp, p = |sin(theta)|. Grazing
// bands run in reverse p order. Refraction is applied to power, not L.
vec2 momentum(bool normal, vec2 t) {
    return (normal ? t : vec2(1.)) * inversesqrt(1. + t * t);
}
// Allocate more resolution near the normal and near the water/air
// critical ray. Knots coincide with bins of both N=16 and N=32.
int knot(bool normal, int k) {
    const int face[5] = int[](0, 2, 5, 10, 16);
    const int grazing[5] = int[](0, 6, 10, 14, 16);
    return normal ? face[k] : grazing[k];
}
vec2 domain(bool normal, int band) {
    return momentum(normal, vec2(knot(normal, band), knot(normal, band + 1)) / 16.);
}
vec4 poles(int k) {
    return vec4(vec3(grid.world.rates[k]), k == 2 ? .0075 : .20);
}
uvec2 checkedHalf(vec4 value) {
    if (any(isnan(value)) || any(greaterThan(abs(value), vec4(65504.)))) {
        atomicOr(bank.invalid, 2u);
        return uvec2(0u);
    }
    return pack4(value);
}
