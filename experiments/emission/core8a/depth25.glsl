// Orthographic finite-slab transport. A flat v1 scene has a zero header.
// The source heights follow the per-dispatch tap order, not the group on disk.
const int Z_PARAMS=7*P, Z_MAP=Z_PARAMS+16, Z_LIGHTS=Z_MAP+4*P;
bool hasDepth(){return scene.data[Z_PARAMS]!=0u;}
float zParam(int i){return uintBitsToFloat(scene.data[Z_PARAMS+i]);}
float lightZ(int j){return uintBitsToFloat(scene.data[Z_LIGHTS+j]);}
float receiverZ(ivec2 p){return uintBitsToFloat(scene.data[Z_MAP+4*pos(p)]);}
vec3 volume(ivec2 p){
    int i=Z_MAP+4*pos(p);
    return uintBitsToFloat(uvec3(scene.data[i+1],scene.data[i+2],scene.data[i+3]));
}

// Entry and exit parameters for the actual slab and its image.
// Unfolding a planar reflection makes both legs share the same XY walk.
vec4 clipZ(vec2 slab,vec2 stepT,float fromZ,float invDz,float twiceMirror){
    if(invDz==0.){
        bool interior=fromZ>slab.x && fromZ<slab.y;
        return interior ? vec4(stepT,0.,0.) : vec4(0.);
    }
    vec2 ends=(slab-fromZ)*invDz;
    vec2 direct=vec2(max(stepT.x,min(ends.x,ends.y)),min(stepT.y,max(ends.x,ends.y)));
    vec2 image=vec2(0.);
    if(twiceMirror>0.){
        vec2 reflected=(twiceMirror-slab.yx-fromZ)*invDz;
        image=vec2(max(stepT.x,reflected.x),min(stepT.y,reflected.y));
    }
    return vec4(direct,image);
}
vec2 chord(vec4 t){return max(vec2(0.),t.yw-t.xz);}

// fromZ and toZ are the *real* endpoints. A positive mirror argument means
// there is one intervening reflection, with the virtual source at 2F - toZ.
float depthVisibility(ivec2 p,vec2 d,float fromZ,float toZ,float mirror,bool attached){
    float twice=2.*mirror;
    float endZ=mirror>0. ? twice-toZ : toZ;
    if(max(fromZ,endZ)<zParam(8)||min(fromZ,endZ)>zParam(9))return 1.;
    float dz=endZ-fromZ;
    float invDz=abs(dz)>1e-6 ? 1./dz : 0.;
    Ray r=ray(p,d);
    float total=length(vec2(r.distance,dz));
    if(total<=1e-6)return 1.;
    float invXY=r.distance>0. ? 1./r.distance : 0.;
    uvec4 receiver=readPixel(p,2);
    uint owner=readPixel(p,4).b;
    bool self=solid(receiver);
    float skin=0.,loss=0.,product=1.;
    vec2 interfaceT=vec2(1.),lastExit=vec2(-1.);
    for(int i=0;i<W+H+1;i++){
        ivec2 at=r.at;
        if(!inside(at))break;
        float t0=r.travelled*invXY;
        // Pure Z rays visit one cell. Never call the integer DDA with
        // extent=(0,0); advance() would then compute 0/0.
        if(r.distance>0.)advance(r);
        float t1=r.distance>0. ? min(1.,r.travelled*invXY) : 1.;
        vec2 segment=vec2(t0,t1);
        if(t1>t0){
            uvec4 hit=readPixel(at,2);
            if((hit.g&2u)!=0u && actorMode(hit)!=1u && !attached){
                vec2 covered=chord(clipZ(vec2(zParam(1),zParam(2)),segment,fromZ,invDz,twice));
                loss+=(covered.x+covered.y)*total*zParam(3);
            }
            if((hit.g&13u)!=0u){
                vec3 body=volume(at);
                vec4 interval=clipZ(body.xy,segment,fromZ,invDz,twice);
                vec2 covered=chord(interval);
                if(solid(hit)){
                    // The artistic penetration is local to the initial
                    // receiver only. It can never make a second wall brighter.
                    self=self && readPixel(at,4).b==owner && interval.x<=t0+1.e-6 && covered.x>0.;
                    if(self){
                        skin+=total*covered.x;
                        covered.x=0.;
                        if(interval.y<t1-1.e-6)self=false;
                    }
                    if(any(greaterThan(covered,vec2(0.)))){
                        if(hit.b==0u)return 0.;
                        float trans=float(hit.b)/255.;
                        // Count each continuous run of translucent solid once,
                        // independently on each leg of a reflected ray.
                        for(int leg=0;leg<2;leg++){
                            if(covered[leg]<=0.)continue;
                            if(interval[2*leg]>lastExit[leg]+1.e-6){
                                product*=interfaceT[leg];
                                interfaceT[leg]=1.;
                            }
                            interfaceT[leg]=min(interfaceT[leg],trans);
                            lastExit[leg]=interval[2*leg+1];
                        }
                    }
                }else{
                    self=false;
                    loss+=total*(covered.x+covered.y)*body.z;
                }
            }else self=false;
            if(loss>12.||product<.00005)return 0.;
        }
        if(r.travelled>=r.distance)break;
    }
    return product*interfaceT.x*interfaceT.y*exp(-loss)*skinResponse(skin,.05*float(receiver.a));
}

// Integral of h² / (pi (h²+r²)²) inside radius R is R² / (R²+h²).
// Bound support before the half-period of the repeated rear artwork.
float sheetKernel(float r2,float h){
    float h2=h*h;
    float radius=min(zParam(10),3.*h);
    float limit=radius*radius;
    if(r2>=limit)return 0.;
    return h2*(limit+h2)/(PI*limit*(r2+h2)*(r2+h2));
}

// Integral of the directional front-fill footprint along the angular gather
// ray. r is the projected radius divided by the receiver-actor separation.
// For axis=(0,0), width=1 this becomes the usual cosine-solid-angle sector.
float angularCover(vec2 dir,vec2 r){
    vec2 axis=vec2(zParam(12),zParam(13));
    float s=max(.18,zParam(14)), a=dot(axis,dir);
    float b2=max(s*s,s*s+dot(axis,axis)-a*a);
    float ib=inversesqrt(b2);
    vec2 u=r-a;
    vec2 v=(a*u/b2-1.)/(u*u+b2)+(a*ib/b2)*atan(u*ib);
    return max(0.,s*s*(v.y-v.x));
}

void rearLighting(ivec2 p,vec3 n,vec2 d,vec3 watts,float zr,float zl,
                  inout vec3 direct,inout vec3 reflected){
    float q=dot(d,d);
    float share=zParam(6),mirror=zParam(4);
    float dz=abs(zr-zl);
    float narrow=(1.-share)*sheetKernel(q,length(vec2(zParam(11),dz)));
    if(narrow>0.){
        float v=depthVisibility(p,d,zr,zl,0.,false);
        // Two-sided colour diffusion within a painted rear sheet.
        vec3 l=normalize(vec3(d,10.+dz));
        direct+=watts*(84.*narrow*v*(.60+.40*max(0.,dot(l,n))));
    }
    float height=2.*mirror-zl-zr;
    // A directional reflector redistributes the same integrated kernel.
    // Shift the lobe, not the ray endpoints or the player's shadow mask.
    vec2 axis=height*vec2(zParam(12),zParam(13));
    vec2 relative=periodicOffset(d-axis);
    float wide=share*zParam(5)*sheetKernel(dot(relative,relative),height*zParam(14));
    if(wide>0.){
        vec2 sourceDelta=relative+axis;
        float v=depthVisibility(p,sourceDelta,zr,zl,mirror,false);
        vec3 l=normalize(vec3(sourceDelta,height));
        reflected+=watts*(84.*wide*v*(.60+.40*max(0.,dot(n,l))));
    }
}
