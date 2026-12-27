import * as THREE from 'three';
import { FluidSurfaceRenderer } from './FluidSurfaceRenderer';
import type { ParticleCloudLayer } from './ParticleCloudLayer';
import type { ViewSettings } from './viewSettings';
import { createFloorGrid, updateFloorGridAppearance } from './backgroundStyles';
import {
  probeWebGLCapabilities,
  type FluidQualityProfile,
  type WebGLCapabilityProfile,
} from './renderCapabilities';

/** Optional presentation passes. Ground decoration is excluded from fitting and picking. */
export class PresentationStage {
  readonly capabilities: WebGLCapabilityProfile;
  readonly supportsWater: boolean;
  private shadow: THREE.Mesh<THREE.PlaneGeometry, THREE.ShadowMaterial>;
  private floorGrid: THREE.GridHelper;
  private background: THREE.WebGLRenderTarget | null = null;
  private stencilFallback = false;
  private fluid: FluidSurfaceRenderer | null = null;
  private clippingPlane: THREE.Plane | null = null;
  private activeLayer: ParticleCloudLayer | null = null;
  private span = 1;
  private readonly sizeVec = new THREE.Vector3();
  private readonly centerVec = new THREE.Vector3();
  private readonly drawBufSize = new THREE.Vector2();

  constructor(
    private renderer: THREE.WebGLRenderer,
    private scene: THREE.Scene,
    capabilities?: WebGLCapabilityProfile
  ) {
    this.capabilities = capabilities ?? probeWebGLCapabilities(renderer);
    this.supportsWater = this.capabilities.supportsWater;
    this.shadow = new THREE.Mesh(
      new THREE.PlaneGeometry(1, 1),
      new THREE.ShadowMaterial({ opacity: 0.24 })
    );
    this.shadow.receiveShadow = true;
    this.shadow.material.depthWrite = false;
    this.shadow.visible = false;
    this.floorGrid = createFloorGrid(24);
    scene.add(this.shadow, this.floorGrid);
  }

  /**
   * True when the offscreen water background FBO carries a valid depth-stencil
   * attachment (`DepthStencilFormat` + `UnsignedInt248Type` on WebGL2).
   */
  get hasStencilBuffer(): boolean {
    if (!this.capabilities.isWebGL2 || this.stencilFallback) return false;
    return this.background ? Boolean(this.background.stencilBuffer) : true;
  }

  private createFallbackBackgroundTarget(
    w: number,
    h: number,
    bgType: THREE.TextureDataType
  ): THREE.WebGLRenderTarget {
    const depthTexture = new THREE.DepthTexture(w, h, THREE.UnsignedIntType);
    depthTexture.format = THREE.DepthFormat;
    return new THREE.WebGLRenderTarget(w, h, {
      type: bgType,
      depthBuffer: true,
      stencilBuffer: false,
      depthTexture,
    });
  }

  private ensureBackgroundTarget(w: number, h: number): THREE.WebGLRenderTarget {
    const bgType = this.capabilities.supportsHalfFloatColorBuffer
      ? THREE.HalfFloatType
      : THREE.UnsignedByteType;
    if (!this.background) {
      if (this.capabilities.isWebGL2 && !this.stencilFallback) {
        let candidate: THREE.WebGLRenderTarget | null = null;
        const prevTarget =
          typeof this.renderer.getRenderTarget === 'function'
            ? this.renderer.getRenderTarget()
            : null;
        try {
          const depthTexture = new THREE.DepthTexture(w, h, THREE.UnsignedInt248Type);
          depthTexture.format = THREE.DepthStencilFormat;
          candidate = new THREE.WebGLRenderTarget(w, h, {
            type: bgType,
            depthBuffer: true,
            stencilBuffer: true,
            depthTexture,
          });
          this.renderer.setRenderTarget(candidate);
          const gl = this.renderer.getContext?.() as
            | WebGLRenderingContext
            | WebGL2RenderingContext
            | undefined;
          if (
            gl &&
            typeof gl.checkFramebufferStatus === 'function' &&
            typeof gl.FRAMEBUFFER === 'number' &&
            typeof gl.FRAMEBUFFER_COMPLETE === 'number'
          ) {
            const status = gl.checkFramebufferStatus(gl.FRAMEBUFFER);
            if (typeof status === 'number' && status !== 0 && status !== gl.FRAMEBUFFER_COMPLETE) {
              throw new Error(`Incomplete depth-stencil FBO: 0x${status.toString(16)}`);
            }
          }
          this.background = candidate;
        } catch {
          candidate?.depthTexture?.dispose();
          candidate?.dispose();
          this.stencilFallback = true;
        } finally {
          if (typeof this.renderer.setRenderTarget === 'function') {
            try {
              this.renderer.setRenderTarget(prevTarget);
            } catch {
              /* ignore restore failure during fallback */
            }
          }
        }
      }
      if (!this.background) {
        this.background = this.createFallbackBackgroundTarget(w, h, bgType);
      }
    } else if (w !== this.background.width || h !== this.background.height) {
      this.background.setSize(w, h);
    }
    return this.background;
  }

  /**
   * Allocates and validates the offscreen water background FBO so callers can
   * query `hasStencilBuffer` deterministically before issuing the water pass.
   */
  prepareWaterTarget(): boolean {
    if (!this.supportsWater) return false;
    const size = this.renderer.getDrawingBufferSize(this.drawBufSize);
    const w = Math.max(1, Math.round(size.x));
    const h = Math.max(1, Math.round(size.y));
    this.ensureBackgroundTarget(w, h);
    return this.hasStencilBuffer;
  }

  setClippingPlane(plane: THREE.Plane | null) {
    this.clippingPlane = plane ? plane.clone() : null;
    this.fluid?.setClippingPlane(this.clippingPlane);
  }

  /**
   * Release stale GPU FBO attachments after a WebGL context loss/restore cycle
   * so the next draw allocates fresh targets on the restored context.
   */
  handleContextRestored() {
    if (this.fluid) {
      this.fluid.dispose();
      this.fluid = null;
    }
    if (this.background) {
      this.background.depthTexture?.dispose();
      this.background.dispose();
      this.background = null;
    }
    this.stencilFallback = false;
  }

  render(
    camera: THREE.Camera,
    layer: ParticleCloudLayer | null,
    bounds: THREE.Box3,
    settings: ViewSettings,
    fluidQuality: FluidQualityProfile = { scale: 1, blurPasses: 4 }
  ) {
    this.span = Math.max(bounds.getSize(this.sizeVec).length(), 0.001);
    const center = bounds.getCenter(this.centerVec);
    this.shadow.position.set(center.x, center.y, bounds.min.z - this.span * 0.015);
    this.shadow.scale.setScalar(this.span * 2.5);
    this.shadow.visible = settings.shadows && settings.lighting && !bounds.isEmpty();

    const showFloorGrid = settings.backgroundStyle === 'grid' && !bounds.isEmpty();
    this.floorGrid.visible = showFloorGrid;
    if (showFloorGrid) {
      this.floorGrid.position.set(center.x, center.y, bounds.min.z - this.span * 0.014);
      this.floorGrid.scale.setScalar(this.span * 2.2);
      updateFloorGridAppearance(this.floorGrid, settings.background);
    }

    this.activeLayer =
      settings.appearance === 'water' && layer?.mesh.visible && this.supportsWater ? layer : null;
    layer?.setSurfaceOnly(!!this.activeLayer);
    if (!this.activeLayer) {
      if (this.fluid) {
        this.fluid.dispose();
        this.fluid = null;
      }
      if (this.background) {
        this.background.depthTexture?.dispose();
        this.background.dispose();
        this.background = null;
      }
      this.renderer.render(this.scene, camera);
      return;
    }
    if (!this.fluid) {
      this.fluid = new FluidSurfaceRenderer(
        this.capabilities.fluidDepthType,
        this.capabilities.supportsFragDepth
      );
      this.fluid.setClippingPlane(this.clippingPlane);
    }
    // Keep the intermediate at the actual drawing-buffer resolution so axes/ticks stay razor sharp;
    // FluidSurfaceRenderer scales only its internal fluid depth/blur targets cleanly via fluidQuality.
    const size = this.renderer.getDrawingBufferSize(this.drawBufSize);
    const w = Math.max(1, Math.round(size.x));
    const h = Math.max(1, Math.round(size.y));
    const background = this.ensureBackgroundTarget(w, h);
    const suppressedCaps: THREE.Object3D[] = [];
    if (!this.hasStencilBuffer) {
      this.scene.traverseVisible((obj) => {
        if (obj.userData?.isSectionStencilCap && obj.visible) {
          obj.visible = false;
          suppressedCaps.push(obj);
        }
      });
    }
    try {
      this.renderer.setRenderTarget(background);
      this.renderer.setViewport(0, 0, w, h);
      this.renderer.render(this.scene, camera);
      this.fluid.render(
        this.renderer,
        this.activeLayer,
        camera,
        background,
        null,
        this.span,
        settings.lighting,
        fluidQuality
      );
    } finally {
      for (let i = 0; i < suppressedCaps.length; i += 1) {
        suppressedCaps[i]!.visible = true;
      }
      this.renderer.setRenderTarget(null);
      const full = this.renderer.getDrawingBufferSize(this.drawBufSize);
      this.renderer.setViewport(0, 0, full.x, full.y);
    }
  }

  dispose() {
    this.scene.remove(this.shadow, this.floorGrid);
    this.shadow.geometry.dispose();
    this.shadow.material.dispose();
    this.floorGrid.geometry.dispose();
    const mats = Array.isArray(this.floorGrid.material)
      ? this.floorGrid.material
      : [this.floorGrid.material];
    mats.forEach((m) => m.dispose());
    this.background?.depthTexture?.dispose();
    this.background?.dispose();
    this.background = null;
    this.fluid?.dispose();
  }
}
