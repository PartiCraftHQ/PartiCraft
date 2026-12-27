import * as THREE from 'three';
import type { ParticleCloudLayer } from './ParticleCloudLayer';
import { particleSurface, particleVertex } from './particleShaders';
import type { FluidQualityProfile } from './renderCapabilities';

const quadVertex = `varying vec2 uvScreen; void main(){uvScreen=uv;gl_Position=vec4(position.xy,0.,1.);}`;
const createTarget = (
  depth = false,
  type: THREE.TextureDataType = THREE.HalfFloatType,
  linearFilter = false
) => {
  const filter = linearFilter ? THREE.LinearFilter : THREE.NearestFilter;
  const result = new THREE.WebGLRenderTarget(1, 1, {
    type,
    minFilter: filter,
    magFilter: filter,
    depthBuffer: depth,
  });
  if (depth) result.depthTexture = new THREE.DepthTexture(1, 1, THREE.UnsignedIntType);
  return result;
};

/** Screen-space fluid: full particle depth + thickness, edge-preserving smoothing,
 * then refractive/Fresnel shading. No mesh generation, solver edits or point sampling.
 * Own one instance per camera viewport to avoid reallocating main/mirror targets each frame.
 */
export class FluidSurfaceRenderer {
  private depth: THREE.WebGLRenderTarget;
  private ping: THREE.WebGLRenderTarget;
  private pong: THREE.WebGLRenderTarget;
  private thickness: THREE.WebGLRenderTarget;
  private backgroundCopy: THREE.WebGLRenderTarget;
  private particles = new THREE.Scene();
  private emptyGeometry = new THREE.BufferGeometry();
  private points = new THREE.Points(this.emptyGeometry);
  private screen = new THREE.Scene();
  private screenCamera = new THREE.Camera();
  private quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
  private fluidWidth = 0;
  private fluidHeight = 0;
  private bgWidth = 0;
  private bgHeight = 0;
  private readonly clearColorScratch = new THREE.Color();
  private readonly fluidCenterScratch = new THREE.Vector3();
  private uniforms = {
    radius: { value: 0.01 },
    depthBias: { value: 0.0 },
    pixels: { value: 600 },
    perspective: { value: true },
    clipEnabled: { value: false },
    clipPlane: { value: new THREE.Vector4(1, 0, 0, 0) },
    shape: { value: 0 },
    scale: { value: 1 },
  };
  setClippingPlane(plane: THREE.Plane | null) {
    this.uniforms.clipEnabled.value = plane !== null;
    if (plane) {
      this.uniforms.clipPlane.value.set(plane.normal.x, plane.normal.y, plane.normal.z, plane.constant);
    }
  }
  private depthMaterial: THREE.ShaderMaterial;
  private thicknessMaterial: THREE.ShaderMaterial;
  private blur: THREE.ShaderMaterial;
  private copy: THREE.ShaderMaterial;
  private composite: THREE.ShaderMaterial;

  constructor(
    depthType: THREE.TextureDataType = THREE.FloatType,
    supportsFragDepth = true
  ) {
    // Use FloatType when EXT_color_buffer_float is present, or HalfFloatType cleanly otherwise.
    this.depth = createTarget(true, depthType, false);
    this.ping = createTarget(false, depthType, true);
    this.pong = createTarget(false, depthType, true);
    this.thickness = createTarget(false, THREE.HalfFloatType, true);
    this.backgroundCopy = createTarget(true, THREE.HalfFloatType, false);

    const fragDepthExt = supportsFragDepth
      ? 'void writeFragDepth(float d) { gl_FragDepth = d; }'
      : 'void writeFragDepth(float d) { /* software/WebGL1 fallback without EXT_frag_depth */ }';

    this.depthMaterial = new THREE.ShaderMaterial({
      uniforms: this.uniforms,
      vertexShader: particleVertex,
      fragmentShader: `${particleSurface}
        ${fragDepthExt}
        uniform float scale;
        void main() {
          vec3 n=particleNormal(); float d=particleDepth(n);
          if(d<=0. || d>=1.) discard;
          writeFragDepth(d);
          gl_FragColor=vec4(-(centerView.z+radius*n.z)/scale,1.,0.,1.);
        }`,
    });
    this.thicknessMaterial = new THREE.ShaderMaterial({
      uniforms: this.uniforms,
      vertexShader: particleVertex,
      fragmentShader: `${particleSurface}
        uniform float scale;
        void main() {vec3 n=particleNormal();gl_FragColor=vec4(2.*radius*n.z/scale,0.,0.,1.);}`,
      blending: THREE.AdditiveBlending,
      transparent: true,
      depthTest: false,
      depthWrite: false,
    });
    this.blur = new THREE.ShaderMaterial({
      uniforms: {
        source: { value: null },
        stepUV: { value: new THREE.Vector2() },
        tolerance: { value: 0.02 },
      },
      vertexShader: quadVertex,
      depthTest: false,
      depthWrite: false,
      fragmentShader: `varying vec2 uvScreen; uniform sampler2D source; uniform vec2 stepUV; uniform float tolerance;
        void main(){
          vec2 c=texture2D(source,uvScreen).rg;
          if(c.g<.5){gl_FragColor=vec4(0.);return;}
          float sum=0., weights=0.;
          for(int i=-4;i<=4;i++){
            vec2 p=texture2D(source,uvScreen+float(i)*stepUV).rg;
            float dz=(p.r-c.r)/max(tolerance,.000001);
            float w=p.g*exp(-float(i*i)/8.-dz*dz*2.);
            sum+=w*p.r;weights+=w;
          }
          gl_FragColor=vec4(sum/max(weights,.00001),1.,0.,1.);
        }`,
    });
    this.copy = new THREE.ShaderMaterial({
      uniforms: { source: { value: null }, sourceDepth: { value: null } },
      vertexShader: quadVertex,
      depthTest: true,
      depthFunc: THREE.AlwaysDepth,
      depthWrite: true,
      fragmentShader: `varying vec2 uvScreen;uniform sampler2D source,sourceDepth;
        ${fragDepthExt}
        void main(){gl_FragColor=texture2D(source,uvScreen);writeFragDepth(texture2D(sourceDepth,uvScreen).r);}`,
    });
    this.composite = new THREE.ShaderMaterial({
      uniforms: {
        source: { value: null },
        sourceDepth: { value: null },
        fluid: { value: null },
        thickness: { value: null },
        texel: { value: new THREE.Vector2() },
        inverseProjection: { value: new THREE.Matrix4() },
        projection: { value: new THREE.Matrix4() },
        inverseView: { value: new THREE.Matrix4() },
        scale: { value: 1 },
        lighting: { value: true },
        perspective: { value: true },
        lightDirection: { value: new THREE.Vector3() },
        alphaMask: { value: false },
      },
      vertexShader: quadVertex,
      depthTest: true,
      depthFunc: THREE.AlwaysDepth,
      depthWrite: true,
      fragmentShader: `
        varying vec2 uvScreen;
        uniform sampler2D source,sourceDepth,fluid,thickness;
        uniform vec2 texel;
        uniform mat4 inverseProjection, projection, inverseView;
        uniform float scale;
        uniform bool lighting, perspective;
        uniform bool alphaMask;
        uniform vec3 lightDirection;
        ${fragDepthExt}
        vec3 viewPoint(vec2 uv,float z){
          vec4 a=inverseProjection*vec4(uv*2.-1.,-1.,1.); a/=a.w;
          vec4 b=inverseProjection*vec4(uv*2.-1.,1.,1.); b/=b.w;
          return a.xyz+(b.xyz-a.xyz)*((-z*scale-a.z)/(b.z-a.z));
        }
        vec3 environment(vec3 direction){
          float sky=smoothstep(-.25,.75,direction.z);
          vec3 c=mix(vec3(.19,.24,.27),vec3(.68,.83,.94),sky);
          float softbox=pow(max(0.,dot(direction,normalize(vec3(-.6,-.25,1.)))),40.);
          return c+vec3(.7)*softbox;
        }
        void main(){
          vec3 background=texture2D(source,uvScreen).rgb;
          float sceneDepth=texture2D(sourceDepth,uvScreen).r;
          vec2 c=texture2D(fluid,uvScreen).rg;
          writeFragDepth(sceneDepth);
          vec3 color=background;
          if(c.g>.5){
            vec3 p=viewPoint(uvScreen,c.r);
            vec4 projected=projection*vec4(p,1.);
            float d=(projected.z/projected.w+1.)*.5;
            if(d<sceneDepth){
              vec2 l=texture2D(fluid,uvScreen-vec2(texel.x,0.)).rg;
              vec2 r=texture2D(fluid,uvScreen+vec2(texel.x,0.)).rg;
              vec2 b=texture2D(fluid,uvScreen-vec2(0.,texel.y)).rg;
              vec2 t=texture2D(fluid,uvScreen+vec2(0.,texel.y)).rg;
              vec3 dx;
              if(l.g>.5 && (r.g<.5 || abs(c.r-l.r)<abs(r.r-c.r))) dx=p-viewPoint(uvScreen-vec2(texel.x,0.),l.r);
              else dx=viewPoint(uvScreen+vec2(texel.x,0.),r.g>.5 ? r.r : c.r)-p;
              vec3 dy;
              if(b.g>.5 && (t.g<.5 || abs(c.r-b.r)<abs(t.r-c.r))) dy=p-viewPoint(uvScreen-vec2(0.,texel.y),b.r);
              else dy=viewPoint(uvScreen+vec2(0.,texel.y),t.g>.5 ? t.r : c.r)-p;
              vec3 n=normalize(cross(dx,dy)); if(n.z<0.)n=-n;
              vec3 v=perspective?normalize(-p):vec3(0.,0.,1.);
              float thick=max(texture2D(thickness,uvScreen).r,.003);
              vec2 offset=n.xy*min(thick*.15,.035);
              vec2 refracted=clamp(uvScreen+offset,texel,1.-texel);
              if(texture2D(sourceDepth,refracted).r<d) refracted=uvScreen;
              vec3 transmittance=exp(-vec3(5.5,1.55,.8)*thick*4.);
              vec3 transmitted=texture2D(source,refracted).rgb*transmittance + vec3(.015,.27,.38)*(1.-transmittance);
              // IOR 1.333 -> normal-incidence reflectance about 0.02.
              float fresnel=.02+.98*pow(1.-max(0.,dot(n,v)),5.);
              vec3 reflected=environment(normalize(mat3(inverseView)*reflect(-v,n)));
              color=lighting ? mix(transmitted,reflected,fresnel) : transmitted;
              if(lighting){
                vec3 h=normalize(lightDirection+v);
                color+=vec3(.8)*pow(max(0.,dot(n,h)),100.);
                color*=.78+.22*max(0.,dot(n,lightDirection));
              }
              writeFragDepth(d);
            }
          }
          gl_FragColor=vec4(color,alphaMask ? (c.g>.5 ? 1. : 0.) : 1.);
        }`,
    });

    this.points.geometry.dispose(); // Geometry is borrowed from the active cloud during each draw.
    for (const material of [this.points.material, this.quad.material].flat()) material.dispose();
    this.points.frustumCulled = false;
    this.quad.frustumCulled = false;
    this.particles.add(this.points);
    this.screen.add(this.quad);
  }

  render(
    renderer: THREE.WebGLRenderer,
    layer: ParticleCloudLayer,
    camera: THREE.Camera,
    background: THREE.WebGLRenderTarget,
    output: THREE.WebGLRenderTarget | null,
    span: number,
    lighting: boolean,
    quality: FluidQualityProfile = { scale: 1, blurPasses: 4 }
  ) {
    const w = background.width,
      h = background.height;
    const fw = Math.max(1, Math.round(w * quality.scale));
    const fh = Math.max(1, Math.round(h * quality.scale));
    if (this.fluidWidth !== fw || this.fluidHeight !== fh) {
      this.fluidWidth = fw;
      this.fluidHeight = fh;
      for (const t of [this.depth, this.ping, this.pong, this.thickness]) t.setSize(fw, fh);
    }
    if (output === background && (this.bgWidth !== w || this.bgHeight !== h)) {
      this.bgWidth = w;
      this.bgHeight = h;
      this.backgroundCopy.setSize(w, h);
    }
    const previous = renderer.getRenderTarget(),
      clear = renderer.getClearColor(this.clearColorScratch),
      alpha = renderer.getClearAlpha();
    const autoClear = renderer.autoClear,
      shadowUpdate = renderer.shadowMap.autoUpdate;
    renderer.autoClear = true;
    renderer.shadowMap.autoUpdate = false;
    try {
      let source = background;
      if (output === background) {
        this.copy.uniforms.source.value = background.texture;
        this.copy.uniforms.sourceDepth.value = background.depthTexture;
        this.pass(renderer, this.copy, this.backgroundCopy);
        source = this.backgroundCopy;
      }
      const radius = layer.displayRadius * 2.4;
      this.uniforms.radius.value = radius;
      this.uniforms.scale.value = span;
      this.uniforms.perspective.value = camera instanceof THREE.PerspectiveCamera;
      this.uniforms.pixels.value = (fh * Math.abs(camera.projectionMatrix.elements[5])) / 2;
      this.points.geometry = layer.mesh.geometry;
      this.points.material = this.depthMaterial;
      renderer.setClearColor(0, 0);
      renderer.setRenderTarget(this.depth);
      renderer.render(this.particles, camera);
      this.points.material = this.thicknessMaterial;
      renderer.setRenderTarget(this.thickness);
      renderer.render(this.particles, camera);
      const geom = layer.mesh.geometry;
      const posAttr = geom.getAttribute('position');
      let distanceToFluid = camera.position.distanceTo(layer.mesh.position);
      if (layer.count > 0 && posAttr && posAttr.count > 0) {
        if (!geom.boundingSphere) {
          geom.computeBoundingSphere();
        }
        if (
          geom.boundingSphere &&
          (!geom.boundingBox || !geom.boundingBox.isEmpty()) &&
          Number.isFinite(geom.boundingSphere.center.x) &&
          Number.isFinite(geom.boundingSphere.center.y) &&
          Number.isFinite(geom.boundingSphere.center.z)
        ) {
          layer.mesh.updateWorldMatrix(true, false);
          this.fluidCenterScratch
            .copy(geom.boundingSphere.center)
            .applyMatrix4(layer.mesh.matrixWorld);
          if (
            Number.isFinite(this.fluidCenterScratch.x) &&
            Number.isFinite(this.fluidCenterScratch.y) &&
            Number.isFinite(this.fluidCenterScratch.z)
          ) {
            distanceToFluid = camera.position.distanceTo(this.fluidCenterScratch);
          }
        }
      }
      const projectedRadius =
        (radius * this.uniforms.pixels.value) /
        (this.uniforms.perspective.value ? Math.max(span * 0.1, distanceToFluid) : 1);
      const step = Math.min(5, Math.max(1, projectedRadius * 0.45));
      this.blur.uniforms.tolerance.value = (radius / span) * 3;
      let smooth = this.depth;
      const passes = Math.max(1, Math.min(4, Math.round(quality.blurPasses)));
      for (let i = 0; i < passes; i++) {
        this.blur.uniforms.source.value = smooth.texture;
        this.blur.uniforms.stepUV.value.set(step / fw, 0);
        this.pass(renderer, this.blur, this.ping);
        this.blur.uniforms.source.value = this.ping.texture;
        this.blur.uniforms.stepUV.value.set(0, step / fh);
        this.pass(renderer, this.blur, this.pong);
        smooth = this.pong;
      }
      const u = this.composite.uniforms;
      u.source.value = source.texture;
      u.sourceDepth.value = source.depthTexture;
      u.fluid.value = smooth.texture;
      u.thickness.value = this.thickness.texture;
      u.texel.value.set(1 / fw, 1 / fh);
      u.scale.value = span;
      u.lighting.value = lighting;
      u.perspective.value = this.uniforms.perspective.value;
      u.projection.value.copy(camera.projectionMatrix);
      u.inverseProjection.value.copy(camera.projectionMatrix).invert();
      u.inverseView.value.copy(camera.matrixWorld);
      u.lightDirection.value
        .set(1, -1, 2)
        .normalize()
        .transformDirection(camera.matrixWorldInverse);
      u.alphaMask.value = output === background;
      this.pass(renderer, this.composite, output);
    } finally {
      this.points.geometry = this.emptyGeometry;
      renderer.setRenderTarget(previous);
      renderer.setClearColor(clear, alpha);
      renderer.autoClear = autoClear;
      renderer.shadowMap.autoUpdate = shadowUpdate;
    }
  }
  private pass(
    renderer: THREE.WebGLRenderer,
    material: THREE.ShaderMaterial,
    destination: THREE.WebGLRenderTarget | null
  ) {
    this.quad.material = material;
    renderer.setRenderTarget(destination);
    renderer.render(this.screen, this.screenCamera);
  }
  dispose() {
    for (const t of [this.depth, this.ping, this.pong, this.thickness, this.backgroundCopy])
      t.dispose();
    for (const m of [
      this.depthMaterial,
      this.thicknessMaterial,
      this.blur,
      this.copy,
      this.composite,
    ])
      m.dispose();
    this.quad.geometry.dispose();
    this.emptyGeometry.dispose();
    // Borrowed point geometry belongs to ParticleCloudLayer.
  }
}
