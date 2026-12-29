// All optical paths, including background light, are in the same XY grid.
// Four visible RGBA8 planes: reference, material, control, receiver.
// Padded optics: sky opening, flags, per-span transmission, source density.
// A density in air is an area emitter; in a solid it emits at the exposed face.
const int PAD=64, STRIDE=W+2*PAD;
const int GRID=STRIDE*(H+2*PAD), PARAM=4*P+2*GRID;
const int AIR_D=2, AIR_B=7;

vec4 param(int index) {
    int k=PARAM+4*index;
    return uintBitsToFloat(uvec4(scene.data[k],scene.data[k+1],scene.data[k+2],scene.data[k+3]));
}
uvec4 world(ivec2 p,int index) {
    uint cell=scene.data[4*P+index*GRID+(p.y+PAD)*STRIDE+p.x+PAD];
    return (uvec4(cell)>>uvec4(0,8,16,24))&255u;
}
uvec4 optics(ivec2 p) {return world(p,0);}
bool inSolve(ivec2 p) {
    int g=int(pc.limit);
    return p.x>=-g && p.x<W+g && p.y>=-g && p.y<H+g;
}
bool inWorld(ivec2 p) {
    return p.x>=-PAD && p.x<W+PAD && p.y>=-PAD && p.y<H+PAD;
}
int airAt(int plane,ivec2 p) {
    int g=int(pc.limit);
    return 2*P+((plane-2)*(H+2*g)+p.y+g)*(W+2*g)+p.x+g;
}
uint samples() {
    uint n=scene.data[PARAM+11];
    return n==0u ? pc.angles : clamp(n,16u,1024u);
}
vec2 direction(uint i,uint count) {
    float theta=(float(i)+.5)*(2.*PI/float(count));
    return vec2(cos(theta),sin(theta));
}

// Apply tau once per contiguous wall, with a separate long-path absorption.
// This function never sees skin depth: a lit surface is not a transmissive wall.
struct Path { float t,wall,thickness; };
void crossCell(inout Path path,uvec4 cell,float ds,bool attached) {
    if(solid(cell)) {
        path.wall=min(path.wall,float(cell.b)/255.);
        path.thickness+=ds;
    } else {
        if(path.thickness>0.) {
            path.t*=path.wall*exp(-.11*max(0.,path.thickness-1.));
            path.thickness=0.;
            path.wall=1.;
        }
        float sigma=opticalLoss(cell,attached);
        if(sigma>0.)path.t*=exp(-sigma*ds);
    }
}
float toDisc(ivec2 p,vec2 d,bool attached) {
    Ray r=ray(p,d);
    Path path=Path(1.,1.,0.);
    if(r.distance==0.)return 1.;
    for(int i=0;i<W+H+4*PAD+1;++i) {
        if(!inWorld(r.at))return 0.;
        uvec4 cell=optics(r.at);
        float ds=advance(r);
        crossCell(path,cell,ds,attached);
        if(path.t*path.wall<.00001)return 0.;
        if(r.travelled>=r.distance)break;
    }
    return path.t*path.wall;
}

// Each angular sample integrates its visible portion of the sky and sheets.
// The rational kernel integrates to 1 over the positive half-line. No term is
// added for reaching the viewport edge or leaving the captured geometry.
vec3 incoming(ivec2 p,vec2 u,vec3 sky,vec3 sheet,vec3 edge) {
    float R=320.;
    Ray r=ray(p,u*R);
    Path path=Path(1.,1.,0.);
    vec3 light=vec3(0.);
    for(int j=0;j<W+H+4*PAD+2;++j) {
        if(!inWorld(r.at))break;
        uvec4 cell=optics(r.at);
        float t0=r.travelled,ds=advance(r);
        if(solid(cell) && path.thickness==0. && cell.a!=0u)
            light+=path.t/(1.+t0/96.)*(float(cell.a)/255.)*edge;
        crossCell(path,cell,ds,false);
        if(path.t*path.wall<.00001)break;
        if(!solid(cell) && (cell.r|cell.a)!=0u) {
            float w=ds*30./((30.+t0)*(30.+r.travelled));
            light+=path.t*w*(float(cell.r)*sky+float(cell.a)*sheet)/255.;
        }
        if(r.travelled>=r.distance)break;
    }
    return light;
}

struct Light {
    vec3 mean;
    vec3 side[4];
};
void clearLight(out Light a) {
    a.mean=vec3(0.);
    for(int j=0;j<4;++j)a.side[j]=vec3(0.);
}
// Face irradiance is normalized by the cosine integral over the circle.
// A one-pixel wall has independent incident light on BOTH sides.
void accumulate(inout Light a,vec3 value,vec2 u) {
    a.mean+=value;
    for(int j=0;j<4;++j)
        a.side[j]+=value*(PI*max(dot(u,vec2(faceNormal[j])),0.));
}
void lamps(inout Light a,ivec2 p) {
    uvec4 owners=uvec4(0);
    for(int j=0;j<4;++j) {
        ivec2 wall=p-faceNormal[j];
        if(inSolve(wall))owners[j]=world(wall,1).a;
    }
    for(uint i=0u;i<pc.count;++i) {
        Source s=taps.entries[i];
        vec2 d=s.disc.xy-vec2(p);
        float d2=dot(d,d),r2=s.disc.z*s.disc.z;
        bool compact=s.face.w>.5;
        if(d2>=(compact?1.:36.)*r2)continue;
        float radius=s.disc.w;
        float inv=inversesqrt(d2+radius*radius);
        vec2 u=d*inversesqrt(max(.0001,d2));
        float angular=dot(s.face.xy,s.face.xy)==0. || d2<.0001 ? 1. : -dot(u,s.face.xy);
        if(angular<=0.)continue;
        float w=1./(1.+.5*d2/r2);
        if(compact)w*=1.-smoothstep(.25,1.,d2/r2);
        float T=toDisc(p,d,s.power.w>.5);
        vec3 value=s.power.rgb*(angular*w*inv*T);
        a.mean+=value;
        for(int j=0;j<4;++j) {
            if(owners[j]!=0u && float(owners[j])==s.face.z)continue;
            // A nearby finite source occupies an arc, not a singular direction.
            float hemi=PI*max(dot(u,vec2(faceNormal[j])),0.);
            a.side[j]+=value*mix(1.,hemi,d2*inv*inv);
        }
    }
}
void traceDirect(inout Light a,ivec2 p) {
    vec4 dome=param(0),key=param(1);
    vec3 sheet=param(2).rgb,edge=param(3).rgb;
    if(any(greaterThan(dome.rgb+key.rgb+sheet+edge,vec3(0.)))) {
        uint n=samples();
        for(uint i=0u;i<n;++i) {
            vec2 u=direction(i,n);
            float c=max(0.,dot(u,vec2(dome.w,key.w)));
            // Mean of max(0,cos)^8 on the unit circle is 35/256.
            float c4=c*c*c*c;
            vec3 sky=dome.rgb+key.rgb*(c4*c4*(256./35.));
            vec3 v=incoming(p,u,sky,sheet,edge);
            accumulate(a,v/float(n),u);
        }
    }
    lamps(a,p);
}

vec3 faceAt(int layer,ivec2 air,ivec2 outward) {
    vec3 v=vec3(0.);
    if(outward.x!=0)v+=field.data[airAt(layer+(outward.x>0?0:1),air)].rgb;
    if(outward.y!=0)v+=field.data[airAt(layer+(outward.y>0?2:3),air)].rgb;
    return (outward.x!=0 && outward.y!=0) ? v*.5 : v;
}
vec3 returned(ivec2 p,vec2 u,int prior) {
    Ray r=ray(p,u*384.);
    ivec2 prev=p;
    float T=1.;
    for(int j=0;j<W+H+4*PAD+1;++j) {
        if(!inSolve(r.at))break;
        uvec4 c=optics(r.at);
        if(solid(c)) {
            vec3 rho=vec3(world(r.at,1).rgb)/255.;
            vec3 f=faceAt(FACES,prev,prev-r.at);
            if(prior!=0)f+=faceAt(prior,prev,prev-r.at);
            float w=1./(1.+r.travelled/108.);
            return f*rho*(T*w*(1.-float(c.b)/255.));
        }
        prev=r.at;
        float ds=advance(r),sigma=opticalLoss(c,false);
        if(sigma>0.)T*=exp(-ds*sigma);
        if(r.travelled>=r.distance || T<.00001)break;
    }
    return vec3(0.);
}
void airField(ivec2 p,uvec4 cell,bool bounce) {
    Light a;
    clearLight(a);
    if(!solid(cell)) {
        if(!bounce)traceDirect(a,p);
        else {
            // B(k+1) = K(D + B(k)). Never reflect post-tone or skin values.
            // The two face arrays ping-pong; never read from the write target.
            uint steps=clamp(scene.data[PARAM+15],1u,3u);
            int prior=pc.passIndex+steps>4u ? (pc.passIndex==2u ? 8 : 12) : 0;
            uint n=samples();
            for(uint i=0u;i<n;++i) {
                vec2 u=direction(i,n);
                accumulate(a,returned(p,u,prior)/float(n),u);
            }
        }
    }
    int offset=bounce ? AIR_B : AIR_D;
    field.data[airAt(offset,p)]=vec4(a.mean,0.);
    int side=bounce ? (pc.passIndex==2u ? 12 : 8) : FACES;
    for(int j=0;j<4;++j)field.data[airAt(side+j,p)]=vec4(a.side[j],0.);
}

// The drawn front of a solid collects light from its own exposed perimeter.
// Stop at the first air texel. Never use this response as the next bounce.
void skin(ivec2 p,float depth,vec2 normal,out vec3 D,out vec3 B) {
    D=vec3(0.); B=vec3(0.);
    uint n=min(96u,samples());
    float lengthLimit=min(156.,depth*27.);
    float coverage=0.;
    vec3 edge=param(3).rgb;
    uint material=readPixel(p,2).r;
    for(uint i=0u;i<n;++i) {
        vec2 u=direction(i,n);
        Ray r=ray(p,u*lengthLimit);
        bool internal=any(greaterThan(edge,vec3(0.)));
        for(int j=0;j<240;++j) {
            ivec2 prev=r.at;
            advance(r);
            if(r.travelled>=r.distance || !inSolve(r.at))break;
            uvec4 c=optics(r.at);
            if(solid(c)) {
                // Inward half of a glowing inclusion. It can illuminate only
                // the contiguous host mineral, and cannot feed a wall bounce.
                if(internal) {
                    internal=inside(r.at) && readPixel(r.at,2).r==material;
                    if(internal && c.a>0u) {
                        float w=skinResponse(r.travelled,depth*3.);
                        float inward=.5*(1.-float(c.b)/255.);
                        D+=edge*(float(c.a)/(255.*float(n))*w*inward);
                        internal=false;
                    }
                }
                continue;
            }
            ivec2 outward=r.at-prev;
            // A short rim and a wider, weaker lobe model in-art scattering.
            // They have no effect on either transmitted or reflected flux.
            float rim=skinResponse(r.travelled,depth);
            float tail=skinResponse(r.travelled,depth*5.4);
            float w=(2./float(n))*mix(rim,tail,.23);
            coverage+=w;
            w*=max(.15,1.+dot(normal,u));
            D+=w*faceAt(FACES,r.at,outward);
            B+=w*faceAt(8,r.at,outward);
            break;
        }
    }
    D/=max(1.,coverage);
    B/=max(1.,coverage);
}
vec3 airLight(ivec2 p,int mean,int sides,vec2 normal) {
    vec3 value=field.data[airAt(mean,p)].rgb;
    vec3 x=field.data[airAt(sides,p)].rgb-field.data[airAt(sides+1,p)].rgb;
    vec3 y=field.data[airAt(sides+2,p)].rgb-field.data[airAt(sides+3,p)].rgb;
    return max(vec3(0.),value+(normal.x*x+normal.y*y)/PI);
}
void shade(ivec2 p,uvec4 cell) {
    uvec4 mat=readPixel(p,1);
    vec2 normal=(vec2(mat.xy)-128.)/127.;
    normal*=mix(.82,.38,float(mat.a)/255.);
    vec3 D,B;
    if(solid(cell))skin(p,max(1.,float(cell.a)*.05),normal,D,B);
    else {
        D=airLight(p,AIR_D,FACES,normal);
        B=airLight(p,AIR_B,8,normal);
    }
    vec3 v=vec3(readPixel(p,3).rgb)/255.;
    vec3 A=mix(v/12.92,pow((v+.055)/1.055,vec3(2.4)),greaterThan(v,vec3(.04045)));
    // The palettes already contain chromatic shading. Keep a small, linear
    // achromatic part of incident energy; it vanishes with the light.
    vec3 diffuseD=mix(D,vec3(dot(D,vec3(1./3.))),.26);
    vec3 diffuseB=mix(B,vec3(dot(B,vec3(1./3.))),.26);
    field.data[DIRECT*P+pos(p)]=vec4(A*diffuseD,max(D.r,max(D.g,D.b)));
    field.data[P+pos(p)]=vec4(A*diffuseB,max(B.r,max(B.g,B.b)));
}
void main() {
    ivec2 p=ivec2(gl_GlobalInvocationID.xy)-int(pc.limit);
    if(!inSolve(p))return;
    if(pc.passIndex<4u)airField(p,optics(p),pc.passIndex!=0u);
    else if(inside(p))shade(p,readPixel(p,2));
}
