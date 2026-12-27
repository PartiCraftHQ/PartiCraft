import * as THREE from 'three';
import type { RigidBody, RigidPose } from './simulationClient';
import {
  SECTION_RIGID_CAP_RENDER_ORDER_BASE,
  SectionStencilCapController,
  type SectionStencilCapEntry,
} from '../Viewport/sectionStencilCap';

/** Public saved poses only: local vertices are centered once, then R*x + c per frame. */
export class RigidBodyLayer {
  readonly group = new THREE.Group();
  private bodies?: RigidBody[];
  private meshes = new Map<number, THREE.Mesh>();
  private lighting = true;
  private clippingPlanes: THREE.Plane[] = [];
  private clippingPlane: THREE.Plane | null = null;
  private clipBounds: THREE.Box3 | null = null;
  private capController: SectionStencilCapController | null = null;
  private capEntries = new Map<number, SectionStencilCapEntry>();

  private material() {
    return this.lighting
      ? new THREE.MeshStandardMaterial({
          color: 0x9ca3af,
          roughness: 0.7,
          metalness: 0.05,
          side: THREE.DoubleSide,
          clippingPlanes: this.clippingPlanes,
        })
      : new THREE.MeshBasicMaterial({
          color: 0x9ca3af,
          side: THREE.DoubleSide,
          clippingPlanes: this.clippingPlanes,
        });
  }

  private disposeSectionCaps() {
    if (this.capController) {
      this.group.remove(this.capController.group);
      this.capController.dispose();
      this.capController = null;
    }
    this.capEntries.clear();
  }

  private syncSectionCaps() {
    if (!this.clippingPlane) {
      this.disposeSectionCaps();
      return;
    }
    if (this.meshes.size === 0) {
      this.capController?.setVisible(false);
      return;
    }
    if (!this.capController) {
      this.capController = new SectionStencilCapController(SECTION_RIGID_CAP_RENDER_ORDER_BASE);
      this.group.add(this.capController.group);
    }
    for (const [bodyId, mesh] of this.meshes) {
      let entry = this.capEntries.get(bodyId);
      if (!entry) {
        entry = this.capController.addSolid(
          mesh.geometry,
          {
            color: 0x9ca3af,
            roughness: 0.7,
            metalness: 0.05,
            lighting: this.lighting,
          },
          { matrix: mesh.matrix }
        );
        this.capEntries.set(bodyId, entry);
      } else {
        entry.syncTransformMatrix(mesh.matrix);
      }
      entry.setVisible(mesh.visible);
    }
    const activeBounds =
      this.clipBounds && !this.clipBounds.isEmpty() ? this.clipBounds : this.bounds();
    this.capController.updatePlane(this.clippingPlane, activeBounds);
    this.capController.setVisible(true);
  }

  getSectionCapVisible(): boolean {
    return Boolean(this.capController?.group.visible);
  }

  setSectionCapVisible(visible: boolean) {
    this.capController?.setVisible(visible);
  }

  setClippingPlane(plane: THREE.Plane | null, bounds?: THREE.Box3 | null) {
    this.clippingPlane = plane ? plane.clone() : null;
    this.clipBounds = bounds && !bounds.isEmpty() ? bounds.clone() : null;
    this.clippingPlanes = plane ? [plane] : [];
    for (const mesh of this.meshes.values()) {
      const mat = mesh.material as THREE.Material;
      mat.clippingPlanes = this.clippingPlanes;
      mat.needsUpdate = true;
    }
    this.syncSectionCaps();
  }

  setLighting(enabled: boolean) {
    if (this.lighting === enabled) return;
    this.lighting = enabled;
    for (const mesh of this.meshes.values()) {
      (mesh.material as THREE.Material).dispose();
      mesh.material = this.material();
    }
    this.capController?.setLighting(enabled);
  }

  update(
    bodies: RigidBody[] | undefined,
    poses: RigidPose[] | undefined,
    visible: boolean,
    sceneOrigin: readonly number[] = [0, 0, 0]
  ) {
    if (bodies !== this.bodies) {
      this.dispose();
      this.bodies = bodies;
      for (const body of bodies ?? []) {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute(
          'position',
          new THREE.Float32BufferAttribute(
            body.vertices.flatMap((vertex) =>
              vertex.map((value, axis) => value - body.local_center_m[axis])
            ),
            3
          )
        );
        geometry.setIndex(body.faces.flat());
        geometry.computeVertexNormals();
        const mesh = new THREE.Mesh(geometry, this.material());
        mesh.name = body.name;
        mesh.matrixAutoUpdate = false;
        this.meshes.set(body.body_id, mesh);
        this.group.add(mesh);
      }
    }
    this.group.visible = visible;
    const ox = sceneOrigin[0] ?? 0;
    const oy = sceneOrigin[1] ?? 0;
    const oz = sceneOrigin[2] ?? 0;
    for (const body of bodies ?? []) {
      const mesh = this.meshes.get(body.body_id)!;
      const pose = poses?.find((item) => item.body_id === body.body_id && item.name === body.name);
      // Missing poses hide the body, including a previously displayed frame.
      mesh.visible = !!pose;
      if (!pose) continue;
      const r = pose.rotation,
        c = pose.center_m;
      mesh.matrix.set(
        r[0][0],
        r[0][1],
        r[0][2],
        c[0] - ox,
        r[1][0],
        r[1][1],
        r[1][2],
        c[1] - oy,
        r[2][0],
        r[2][1],
        r[2][2],
        c[2] - oz,
        0,
        0,
        0,
        1
      );
      mesh.matrixWorldNeedsUpdate = true;
    }
    this.syncSectionCaps();
    this.group.updateMatrixWorld(true);
  }

  bounds() {
    const box = new THREE.Box3();
    if (this.group.visible)
      for (const mesh of this.meshes.values()) {
        if (mesh.visible) box.expandByObject(mesh);
      }
    return box;
  }

  dispose() {
    this.disposeSectionCaps();
    for (const mesh of this.meshes.values()) {
      mesh.geometry.dispose();
      (mesh.material as THREE.Material).dispose();
    }
    this.group.clear();
    this.meshes.clear();
    this.bodies = undefined;
  }
}
