// 8A specialization of the material lab. XY and Z are both in native pixels.
// Input planes 0..2 keep the normal lab layout. 3 is linear transport reflectance;
// 4 is aperture / receiving layer / moving solid ID / receiver Z. 5..6 are the sparse
// connected aperture table. Only the rear plane is periodic, never screen-space XY.
const int PROJECTED=7, REAR=8, CROSS_RETURN=9, ART_BOUNCE=10, PORTS=11;
const vec2 period=vec2(W,H);

vec3 reflectance(ivec2 p) {return vec3(readPixel(p,3).rgb)/255.;}
uint portCount() {return min(scene.data[5*P],uint(P/4));}
vec3 responseNormal(ivec2 p) {
    vec2 xy=(vec2(readPixel(p,1).xy)-128.)/127.;
    return normalize(vec3(xy,sqrt(max(.001,1.-dot(xy,xy)))));
}
// Integral over a disc of radius 3h is .9; renormalize before cutting off.
// A unit field is approximately a unit field regardless of virtual depth.
float footprint(float d2,float h) {
    float h2=h*h;
    if(d2>=9.*h2)return 0.;
    return h2/(.9*PI*(d2+h2)*(d2+h2));
}
vec2 periodicOffset(vec2 d) {return d-period*round(d/period);}
float facing(vec2 d,vec2 axis) {
    if(dot(axis,axis)==0.)return 1.;
    return max(0.,-dot(d,axis)*inversesqrt(max(1.,dot(d,d))));
}
float spreading(float d2,float radius,float reach) {
    float f=max(0.,1.-d2/(reach*reach));
    return f*f*inversesqrt(d2+radius*radius);
}

#include "depth25.glsl"

// Optional front-side diffuse return. Only the *light* on a named rear
// receiver is split; a backlit crack cannot shadow its own emission. The
// projected silhouette is bilinear and never wraps at a screen edge.
float castMask(ivec2 p){
    if(!inside(p))return 0.;
    return actorMode(readPixel(p,2))==3u ? 1. : 0.;
}
float frontBlocked(ivec2 p,vec2 delta){
    vec2 q=vec2(p)+delta;
    ivec2 at=ivec2(floor(q));
    vec2 f=fract(q);
    float a=mix(castMask(at),castMask(at+ivec2(1,0)),f.x);
    float b=mix(castMask(at+ivec2(0,1)),castMask(at+ivec2(1,1)),f.x);
    float mask=mix(a,b,f.y);
    if(mask<=0.)return 0.;
    // Only use the front path over an open sightline. A player behind
    // another wall must not change the light on this side of it.
    Ray r=ray(p,delta);
    if(r.distance==0.)return 0.;
    for(int i=0;i<W+H+1;i++){
        if(!inside(r.at)||solid(readPixel(r.at,2)))return 0.;
        advance(r);
        if(r.travelled>=r.distance)break;
    }
    return mask;
}

// 1. Two distinct transforms: visible illumination follows the exact layer UV;
// the broad rear -> gameplay source is anchored at a fixed room-camera phase.
// Local lights explicitly illuminate rear material at its own depth.
void project(ivec2 p,uvec4 gate) {
    int i=pos(p);
    vec3 projected=vec3(0.),incident=vec3(0.);
    vec3 transmitted=vec3(0.),mirror=vec3(0.);
    bool aperture=gate.r>0u, receiver=gate.g>0u;
    if(aperture||receiver){
        float z=float(gate.a);
        vec3 n=responseNormal(p);
        float frontShare=float(readPixel(p,3).a)/255.;
        for(uint j=0u;j<pc.count;j++){
            Source s=taps.entries[j];
            vec2 d=s.disc.xy-vec2(p);
            if(s.face.w>1.5){
                if(!aperture)continue;
                d=periodicOffset(d);
                float q=dot(d,d);
                if(hasDepth()){
                    float gap=max(1.,abs(zParam(7)-lightZ(int(j))));
                    vec3 injection=s.power.rgb*(.45*footprint(q,gap)+.55*footprint(q,28.));
                    projected+=injection;
                    if(any(greaterThan(injection,vec3(0.))))
                        transmitted+=injection*depthVisibility(p,d,zParam(7),lightZ(int(j)),0.,false);
                }else{
                    // Keep the original multiply-add intact for v1 recordings.
                    projected+=s.power.rgb*(.45*footprint(q,s.disc.z)+.55*footprint(q,28.));
                }
            }else if(s.face.w>.5){
                if(!receiver)continue;
                d=periodicOffset(d);
                if(hasDepth()){
                    rearLighting(p,n,d,s.power.rgb,receiverZ(p),lightZ(int(j)),incident,mirror);
                    continue;
                }
                float q=dot(d,d);
                float dz=abs(z-s.disc.z);
                float weight=.57*footprint(q,sqrt(49.+dz*dz))+.43*footprint(q,24.);
                if(weight<=0.)continue;
                // Rear rock at -z, actor at 0, virtual return plane at +12.
                // The split sums to the previous irradiance without a blocker.
                if(frontShare>0.)weight*=1.-frontShare*frontBlocked(p,d*(z/(z+12.)));
                vec3 l=normalize(vec3(d,10.+dz));
                incident+=s.power.rgb*(84.*weight*(.60+.40*max(0.,dot(l,n))));
            }else if(receiver){
                float q=dot(d,d);
                if(q>=s.disc.z*s.disc.z)continue;
                float cosine=facing(d,s.face.xy);
                if(cosine<=0.)continue;
                float vis,dz=z;
                if(hasDepth()){
                    float h=lightZ(int(j)),zr=receiverZ(p);
                    dz=h-zr;
                    if(q+dz*dz>=s.disc.z*s.disc.z)continue;
                    vis=depthVisibility(p,d,zr,h,0.,s.power.w>.5);
                }else vis=visibility(p,d,readPixel(p,2),s.power.w>.5);
                vec3 l=hasDepth() ? vec3(d,dz)*inversesqrt(max(.0001,q+dz*dz)) : normalize(vec3(d,z));
                float gain=spreading(q+dz*dz,s.disc.w,s.disc.z);
                incident+=s.power.rgb*(gain*vis*cosine*(.35+.65*max(0.,dot(n,l))));
            }
        }
    }
    field.data[PROJECTED*P+i]=vec4(projected,aperture?1.:0.);
    field.data[REAR*P+i]=vec4(incident,0.);
    // Scratch until the Direct pass. Keep the unoccluded projection for
    // motion checks; never feed mirror (already bounced) into reducePort.
    field.data[DIRECT*P+i]=vec4(transmitted,0.);
    field.data[FLAT*P+i]=vec4(mirror,0.);
}

// 2. One quadrature node per connected opening in a world-aligned 8x8 bin.
// Integrate the primary injection and a separate return from lit rear rock.
// Keep their weights linear: a moving player or a different light gain may
// not move the chosen sample to the opposite side of a thin wall.
void reducePort(int index) {
    if(uint(index)>=portCount())return;
    uint span=scene.data[5*P+1+2*index];
    int first=int(span&65535u),count=int(span>>16u);
    uint sampleId=scene.data[5*P+2+2*index];
    if(first+count>P||sampleId>=uint(P))return;
    vec3 primary=vec3(0.),returned=vec3(0.),old=vec3(0.);
    for(int j=0;j<count;j++) {
        int q=int(scene.data[6*P+first+j]);
        if(q<0 || q>=P)continue;
        ivec2 at=ivec2(q%W,q/W);
        // Remove the covered fraction of this port, not the whole 8x8 cell.
        // Keep its position fixed: moving the centroid can brighten other rays.
        if(!hasDepth()&&actorMode(readPixel(at,2))>=2u)continue;
        primary+=field.data[(hasDepth()?DIRECT:PROJECTED)*P+q].rgb;
        vec3 incoming=field.data[REAR*P+q].rgb;
        // Convert diffuse radiance on one pixel of rock into XY sample power.
        // This coefficient belongs to the finite-radius 2D kernel, not to E.
        float coupling=.0052;
        returned+=incoming*reflectance(at)*coupling;
        old+=incoming*colour(at)*coupling;
    }
    int w=PORTS*P+index*4;
    int id=int(sampleId);
    field.data[w]=vec4(float(id%W),float(id/W),0.,0.);
    field.data[w+1]=vec4(primary,0.);
    field.data[w+2]=vec4(returned,0.);
    field.data[w+3]=vec4(old,0.);
}

// 3. Direct plus one rear -> front diffuse return. The return is NEVER used as
// a fresh source at a wall face. Write incoming energy per actual exposed face.
void illuminate(ivec2 p,uvec4 surface,uvec4 geom) {
    int k=pos(p);
    vec3 direct=vec3(0.),plain=vec3(0.),returned=vec3(0.),old=vec3(0.);
    vec3 faces[4];
    for(int side=0;side<4;side++)faces[side]=vec3(0.);
    if(geom.g>0u){
        direct=colour(p)*field.data[REAR*P+k].rgb;
        plain=direct;
        if(hasDepth()){
            returned=colour(p)*field.data[FLAT*P+k].rgb;
            old=returned;
        }
    }else if(matched(surface)){
        int openSides=0;
        if(solid(surface)){
            for(int side=0;side<4;side++){
                ivec2 outside=p+faceNormal[side];
                if(inside(outside)&&!solid(readPixel(outside,2)))openSides|=1<<side;
            }
        }
        vec3 A=colour(p),n=responseNormal(p);
        float scale=(surface.g&16u)!=0u?1.:.72;
        float strength=scale*clamp(2.7*sqrt(max(A.r,max(A.g,A.b))),.025,1.);
        uvec4 map=readPixel(p,1);
        float zr=hasDepth()?receiverZ(p):0.;
        float rough=max(.12,float(map.a)/255.);
        // The packed list has all XY sources before any rear-sheet sources.
        int localCount=0;
        for(uint j=0u;j<pc.count;++j) {
            if(taps.entries[j].face.w!=0.)break;
            localCount++;
        }
        for(int j=0;j<localCount+int(portCount());j++){
            bool port=j>=localCount;
            int addr=PORTS*P+(j-localCount)*4;
            vec4 disc;
            vec3 power;
            bool attached=false;
            float angular=1.;
            if(port){
                disc=vec4(field.data[addr].xy,130.,10.);
                power=field.data[addr+1].rgb;
            }else{
                Source s=taps.entries[j];
                if(geom.b!=0u && uint(s.face.z)==geom.b)continue;
                disc=s.disc;
                power=s.power.rgb;
                angular=facing(disc.xy-vec2(p),s.face.xy);
                attached=s.power.w>.5;
            }
            vec2 d=disc.xy-vec2(p);
            float d2=dot(d,d);
            float zl=0.;
            if(hasDepth()){
                zl=port ? zParam(7) : lightZ(j);
                d2+=(zl-zr)*(zl-zr);
            }
            if(d2>=disc.z*disc.z||angular<=0.)continue;
            vec3 returnedFlux=vec3(0.),oldFlux=vec3(0.);
            if(port&&d2<82.*82.){
                float falloff=spreading(d2,12.,82.);
                returnedFlux=field.data[addr+2].rgb*falloff;
                oldFlux=field.data[addr+3].rgb*falloff;
            }
            bool primary=any(greaterThan(power,vec3(0.)));
            if(!primary && !any(greaterThan(returnedFlux+oldFlux,vec3(0.))))continue;
            vec3 incident=power*(angular*spreading(d2,disc.w,disc.z));
            if(primary && openSides!=0){
                for(int side=0;side<4;side++){
                    if((openSides&(1<<side))==0)continue;
                    ivec2 face=faceNormal[side];
                    float nl=dot(d,vec2(face))*inversesqrt(max(1.,d2));
                    if(nl<=0.)continue;
                    ivec2 air=p+face;
                    float t=hasDepth() ? depthVisibility(air,d-vec2(face),zr,zl,0.,attached)
                                       : visibility(air,d-vec2(face),readPixel(air,2),attached);
                    faces[side]+=incident*(nl*t*(1.-float(surface.b)/255.));
                }
            }
            float vis=hasDepth() ? depthVisibility(p,d,zr,zl,0.,attached)
                                 : visibility(p,d,surface,attached);
            if(vis<=0.)continue;
            float z=hasDepth() ? zl-zr : max(2.,6.+disc.w*2.6-3.8*float(map.b)/255.);
            vec3 l=hasDepth() ? vec3(d,z)*inversesqrt(max(.0001,d2)) : normalize(vec3(d,z));
            vec3 diffuse=A*((.19+.81*max(0.,dot(n,l)))*scale*vis);
            // A light may now be below the receiver. The flat diagnostic
            // uses the same one-sided cosine as the normal-mapped path.
            plain+=A*((.19+.81*max(0.,l.z))*scale*vis)*incident;
            if(primary){
                float spec=l.z<=-1. ? 0. : highlight(n,l,rough,surface.r==3u);
                direct+=(diffuse+vis*strength*spec)*incident;
            }
            returned+=diffuse*returnedFlux;
            old+=diffuse*oldFlux;
        }
    }
    field.data[DIRECT*P+k]=vec4(direct,0.);
    field.data[FLAT*P+k]=vec4(plain,0.);
    for(int side=0;side<4;side++)field.data[(FACES+side)*P+k]=vec4(faces[side],0.);
    field.data[CROSS_RETURN*P+k]=vec4(returned,0.);
    field.data[ART_BOUNCE*P+k]=vec4(old,0.);
}

vec3 faceAt(ivec2 at,ivec2 normal){
    vec3 flux=vec3(0.);
    if(normal.x!=0)flux+=field.data[(FACES+(normal.x>0?0:1))*P+pos(at)].rgb;
    if(normal.y!=0)flux+=field.data[(FACES+(normal.y>0?2:3))*P+pos(at)].rgb;
    return (normal.x!=0&&normal.y!=0)?.5*flux:flux;
}
void traceBounce(ivec2 p,vec2 dir,uvec4 receiver,float h2,
                 inout vec3 reflected,inout vec3 legacy,inout float cover){
    Ray r=ray(p,dir*float(pc.limit));
    ivec2 prev=p;
    bool self=solid(receiver);
    float skin=0.,loss=0.,mediumLoss=0.;
    for(int i=0;i<132;i++){
        if(!inside(r.at))break;
        ivec2 at=r.at;
        uvec4 hit=readPixel(at,2);
        float start=r.travelled,ds=advance(r);
        if(ds>.00001){
            if(self&&solid(hit))skin+=ds;
            else{
                self=false;
                if(solid(hit)){
                    if(!matched(hit)||(!hasDepth()&&loss>10.))return;
                    vec3 incoming;
                    if(hasDepth()){
                        float zr=receiverZ(p),zf=receiverZ(at);
                        float distanceToFace=length(vec2(start,zf-zr));
                        // Stop on the air side of the selected wall face.
                        float vis=depthVisibility(p,vec2(prev-p),zr,zf,0.,false);
                        float f=max(0.,1.-distanceToFace/float(pc.limit));
                        incoming=faceAt(at,prev-at)*(f*f*vis);
                    }else{
                        // Preserve the multiplication order of legacy FP32 bases.
                        float f=max(0.,1.-start/float(pc.limit));
                        incoming=faceAt(at,prev-at)*(f*f*exp(-loss)*skinResponse(skin,.05*float(receiver.a)));
                    }
                    reflected+=incoming*reflectance(at);
                    legacy+=incoming*colour(at);
                    return;
                }
                // Front-facing diffuse fill sees a finite player silhouette.
                // Integrate h²/[pi (r²+h²)²] over the radial strip [start,end]
                // exactly. A solid intervening wall already terminated this ray.
                if(actorMode(hit)==3u && h2>0.){
                    float finish=r.travelled;
                    float sector=h2/(h2+start*start)-h2/(h2+finish*finish);
                    if(hasDepth()&&zParam(15)>0.){
                        float along=angularCover(dir,vec2(start,finish)*inversesqrt(h2));
                        sector=mix(sector,along,zParam(15));
                    }
                    cover+=sector*exp(-mediumLoss)*skinResponse(skin,.05*float(receiver.a));
                }
                float tau=ds*opticalLoss(hit,false);
                if((hit.g&2u)==0u)mediumLoss+=tau;
                loss+=tau;
            }
        }
        if(r.travelled>=r.distance||mediumLoss>10.)break;
        prev=at;
    }
}

// 4. Compare independent reflectance against painted albedo in the same pass,
// with identical ray directions and masks. Display albedo is unchanged.
void gather(ivec2 p,uvec4 surface,uvec4 geom) {
    vec3 physical=vec3(0.),legacy=vec3(0.);
    float cover=0.;
    if(matched(surface)){
        // Apparent separation from the play plane in native pixels. Closer
        // receivers resolve a narrower contact region than distant parallax.
        float h=geom.g>0u ? float(geom.a) : (solid(surface) ? 3. : 6.);
        if(hasDepth()){
            float zr=receiverZ(p);
            // A receiver intersecting the slab has a finite separation
            // from its front half, not a point singularity at the centre.
            h=zr>=zParam(2) ? 0. : max(.5*(zParam(2)-zParam(1)),.5*(zParam(1)+zParam(2))-zr);
        }
        for(uint i=0u;i<pc.angles;i++){
            float angle=(float(i)+.5)*(2.*PI/float(pc.angles));
            traceBounce(p,vec2(cos(angle),sin(angle)),surface,h*h,physical,legacy,cover);
        }
        if(hasDepth())cover*=1.-exp(-zParam(3)*max(0.,zParam(2)-max(zParam(1),receiverZ(p))));
        cover=round(clamp(cover/float(pc.angles),0.,1.)*255.)/255.;
        vec3 weight=colour(p)*(.65/float(pc.angles));
        if(geom.g>0u)weight*=1./(1.+.042*float(geom.a));
        physical*=weight;
        legacy*=weight;
    }
    int k=pos(p);
    field.data[BOUNCE*P+k]=vec4(physical+field.data[CROSS_RETURN*P+k].rgb,cover);
    field.data[ART_BOUNCE*P+k]+=vec4(legacy,0.);
}

void main(){
    ivec2 p=ivec2(gl_GlobalInvocationID.xy);
    if(!inside(p))return;
    uvec4 surface=readPixel(p,2),geom=readPixel(p,4);
    if(pc.passIndex==0u)project(p,geom);
    else if(pc.passIndex==1u)reducePort(pos(p));
    else if(pc.passIndex==2u)illuminate(p,surface,geom);
    else gather(p,surface,geom);
}
