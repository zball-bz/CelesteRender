// Two extra world-anchored tracks through the root hierarchy. Given
// uniform fractional endpoints x0,x1, floor(2*x1-x0) is -1,0,+1 with
// probabilities 1/4,1/2,1/4. The alternating pair (k,k+1) realizes both
// non-central continuations without widening the hierarchy. This is a
// closure beyond the second slab, not an exact continuous light field.
layout(std430, binding = 2) buffer Root {
    uvec2 data[];
} grad;

void main() {
    int id = int(gl_GlobalInvocationID.x), n = pc.n;
    int line = id % (rows() + 1), k = id / (rows() + 1) - n;
    if (k >= n)
        return;
    int count = blocks(n);
    for (int side = 0; side < 2; ++side) {
        bool positive = side == 0;
        int y = line;
        vec3 acc = vec3(0.);
        for (int i = 0; i < count; ++i) {
            int b = positive ? count - 1 - i : i;
            bool high = ((b + pc.phase / n + pc.parity) & 1) != 0;
            int a = k + int(high), next = k + int(!high);
            int v = positive ? wrap(y - a) : y;
            // For a given parity, (k,line) maps one-to-one to the
            // destination. The two senses use separate 8-byte records.
            int idx = 2 * slot(b, a, v, n) + side;
            float w = cone(n, a).x;
            float weight = .25 * min(1., cone(n, next).x / w);
            int other = 2 * a - next;
            // Renormalize the first in-place update for the second one.
            if (pc.parity == 0 && abs(other) <= n)
                weight /= 1. - .25 * min(1., cone(n, other).x / w);
            vec4 center = unpack4(grad.data[idx]);
            grad.data[idx] = pack4(vec4(mix(center.rgb, acc * w, weight), center.a));
            int dir = director(n, a, positive);
            vec3 sky = grid.world.diffuse[pc.order] / grid.world.units.x *
                       (grid.world.dome.rgb + (cones.data[dir].x * grid.world.gradient.rgb +
                                              cones.data[dir + 4 * 6144].x * grid.world.lobe.rgb) / w);
            Interval q = readRay(b, a, v, n);
            vec3 local = positive ? q.e.b : q.e.f;
            vec3 aperture = positive ? q.e.sb : q.e.sf;
            acc = local + sky * aperture + exp(-lambda() * lengthOf(n, a)) * q.t * acc;
            y = positive ? v : wrap(y + a);
        }
    }
}
