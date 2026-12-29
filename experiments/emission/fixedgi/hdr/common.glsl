// Screen-space records packed by water_view.camera_layers(). Coordinates
// refer to the native pixel grid, not the padded transport canvas.
const int W = 320, H = 180, P = W * H;
const uint WET = 1u, ACTOR = 2u, DYE = 4u, CREST = 8u, FALL = 16u;
const uint FRONT = 32u, OPEN = 64u, MOVABLE = 128u;
const vec3 BEAM_TINT = vec3(.18, .64, 1.04);
layout(local_size_x = 16, local_size_y = 8) in;
layout(push_constant) uniform CameraSettings {
    int guard;
    float strength;
} pc;

struct Pixel {
    uvec4 geometry; // flags | pool << 8, UV | reflected UV << 16, pigment, background
    uvec4 overlays; // premultiplied foreground, veil + sheet alpha, depth, slope
    vec4 glow;      // authored emissive RGB, reflection weight
};
struct Light {
    vec4 base;     // lit world, energy at the receiver
    vec4 water;    // exchangeable linear scattering, guide
    vec4 separate; // material response excluded from local redistribution
};
struct Medium {
    vec4 through;
    vec4 nearSide;
    vec4 halfPath;
    vec4 exchange;
};
layout(std430, binding = 0) readonly buffer Camera {
    Pixel data[];
} camera;

bool has(uint flags, uint bits) {
    return (flags & bits) != 0u;
}
bool inside(ivec2 p) {
    return all(greaterThanEqual(p, ivec2(0))) && p.x < W && p.y < H;
}
int indexOf(ivec2 p) {
    return p.y * W + p.x;
}
bool connected(ivec2 p, uint pool) {
    if (!inside(p) || pool == 0u)
        return false;
    uint flags = camera.data[indexOf(p)].geometry.x;
    return has(flags, MOVABLE) && (flags >> 8u) == pool;
}
vec3 linear(vec3 x) {
    return mix(x / 12.92, pow((x + .055) / 1.055, vec3(2.4)), greaterThan(x, vec3(.04045)));
}
float uncovered(uint rgba) {
    // Subtract in integers: a fused 1 - 255 * (1/255) can go negative,
    // which would make the extended transfer function ill-defined at black.
    return float(255u - (rgba >> 24u)) / 255.;
}
