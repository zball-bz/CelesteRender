// One broad radiance density and one concentrated component per angle.
// RGB is signed: never clip a fitted exponential before the final resolve.
// Positions are local to the receiving face, increasing in the scan direction.
struct Packet {
    uvec2 broad;
    uvec2 tip;
    uint span;
};
struct Beam {
    vec4 wide; // RGB and the independent coating response
    vec3 pencil;
    vec2 span;
    float offset; // fractional part of 9 * p_x^2
};
Beam dark() {
    return Beam(vec4(0.), vec3(0.), vec2(0., 1.), .5);
}
Beam unpackBeam(Packet w) {
    vec4 tip = unpack4(w.tip);
    return Beam(unpack4(w.broad), tip.xyz, unpackUnorm2x16(w.span), clamp(tip.w, .00049, .99951));
}
Packet packBeam(Beam a) {
    return Packet(pack4(a.wide), pack4(vec4(a.pencil, a.offset)), packUnorm2x16(a.span));
}
float mass(vec3 v) {
    return dot(abs(v), vec3(.21, .72, .07));
}
void scaleBeam(inout Beam a, float w) {
    a.wide *= w;
    a.pencil *= w;
}
void addPencil(inout Beam a, vec3 value, vec2 span, float offset) {
    float left = mass(a.pencil), right = mass(value);
    if (right > 0.) {
        a.span = left > 0. ? vec2(min(a.span.x, span.x), max(a.span.y, span.y)) : span;
        a.offset = mix(a.offset, offset, right / (left + right));
        a.pencil += value;
    }
}
void mergeBeam(inout Beam a, Beam b) {
    a.wide += b.wide;
    addPencil(a, b.pencil, b.span, b.offset);
}
