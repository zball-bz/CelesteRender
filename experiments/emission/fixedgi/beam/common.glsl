#include "optics.glsl"

layout(push_constant) uniform Parameters {
    int pad, guard, order, bounce;
    int mode, diagonal, first, parity;
} pc;

const float PI = 3.14159265359;
const int ANGLES = 16;
const uint MAX_EDGES = 16384u;
const uint SLOT = 32767u, STRAIGHT = 32768u;
#define WIDTH (320 + 2 * pc.pad)
#define HEIGHT (180 + 2 * pc.pad)
#define CELLS (WIDTH * HEIGHT)
#define EDGE_BANK uint count; uint invalid; vec4 sky[128]; uvec4 edges[]

int address(ivec2 p) {
    return atGrid(p + 96 - pc.pad);
}
bool inside(ivec2 p) {
    return all(greaterThanEqual(p, ivec2(0))) && all(lessThan(p, ivec2(WIDTH, HEIGHT)));
}
const ivec2 axis[4] = ivec2[](ivec2(1, 0), ivec2(-1, 0), ivec2(0, 1), ivec2(0, -1));

// Links hold one slot per *undirected* dielectric boundary. Bit 15 marks
// a straight crossing, which is advanced immediately instead of queued.
struct Cell {
    uvec4 route;          // refractive class + neighbours, x links, y links, face T
    uvec4 optical;        // RGB + coating extinction, volumetric density
    uvec4 surface[2];     // four incoming wall radiances
    uvec4 lobes[2];       // four directional emitter coefficients
};
struct Moments {
    vec4 J, X, Y;
    float pencil;
};
struct Incident {
    vec4 mean;
    vec4 face[4];
};
