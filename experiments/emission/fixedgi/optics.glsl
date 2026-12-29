// Transport ABI, independent of capture formats, material names and owners.
// p = (x+96,y+96) in a 512x372 canvas. All colours are linear, not sRGB.
const int P = 320 * 180, G = 512 * 372;
const int PROJECTION_MASK = 63 * G;
struct Material {
    uvec2 medium;   // extinction RGB / -1 (volume) or transmission (surface)
    uvec2 response; // single-scatter albedo or surface rho*(1-tau) / opening
    uvec2 emission; // distributed emission or surface radiance / excitation power
    uvec2 body;     // intrinsic emissivity / directional aperture amplitude
};
struct World {
    vec4 dome;      // direction-independent aperture radiance
    vec4 gradient;  // signed vertical coefficient
    vec4 lobe;      // ordinary angular distribution
    vec4 direction; // unit direction towards lobe, exponent, normalization
    vec4 rates;     // extinction poles in inverse pixels
    vec4 diffuse;   // distributed-emission weights
    vec4 boundary;  // boundary-emission weights
    vec4 volume;    // response of a luminous absorbing medium
    vec4 key;       // finite-range angular lobe, RGB plus detector energy
    vec4 units;     // HDR scale and fixed-point unit, inverse directional length, short-range moment gain
};
uvec2 pack4(vec4 a) {
    return uvec2(packHalf2x16(a.xy), packHalf2x16(a.zw));
}
vec4 unpack4(uvec2 a) {
    return vec4(unpackHalf2x16(a.x), unpackHalf2x16(a.y));
}
vec3 spectrum(uvec2 a) {
    return vec3(unpackHalf2x16(a.x), unpackHalf2x16(a.y).x);
}
float tail(uvec2 a) {
    return unpackHalf2x16(a.y).y;
}
bool boundary(Material a) {
    return tail(a.medium) >= 0.;
}
int atGrid(ivec2 at) {
    return at.y * 512 + at.x;
}
