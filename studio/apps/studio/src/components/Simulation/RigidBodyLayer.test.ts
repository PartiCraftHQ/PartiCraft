import * as THREE from 'three';
import { expect, it } from 'vitest';
import { RigidBodyLayer } from './RigidBodyLayer';
import type { RigidBody, RigidPose } from './simulationClient';

it('applies actual translated/rotated poses on each frame, hides missing poses and keeps neutral material', () => {
  const bodies: RigidBody[] = [
    {
      body_id: 2,
      name: 'finger',
      local_center_m: [1, 0, 0],
      vertices: [
        [1, 0, 0],
        [2, 0, 0],
        [1, 1, 0],
      ],
      faces: [[0, 1, 2]],
    },
  ];
  const pose: RigidPose = {
    body_id: 2,
    name: 'finger',
    center_m: [4, 5, 6],
    rotation: [
      [1, 0, 0],
      [0, 1, 0],
      [0, 0, 1],
    ],
  };
  const layer = new RigidBodyLayer();
  layer.update(bodies, [pose], true);
  const mesh = layer.group.children[0] as THREE.Mesh;
  expect(new THREE.Vector3(1, 0, 0).applyMatrix4(mesh.matrixWorld).toArray()).toEqual([5, 5, 6]);
  const material = mesh.material as THREE.MeshStandardMaterial;
  const color = material.color.getHex();
  layer.update(
    bodies,
    [
      {
        ...pose,
        center_m: [7, 8, 9],
        rotation: [
          [0, -1, 0],
          [1, 0, 0],
          [0, 0, 1],
        ],
      },
    ],
    true
  );
  expect(layer.group.children[0]).toBe(mesh);
  expect(new THREE.Vector3(1, 0, 0).applyMatrix4(mesh.matrixWorld).toArray()).toEqual([7, 9, 9]);
  expect(material.color.getHex()).toBe(color);
  expect(material.vertexColors).toBe(false);
  layer.setLighting(false);
  expect(mesh.material).toBeInstanceOf(THREE.MeshBasicMaterial);
  expect((mesh.material as THREE.MeshBasicMaterial).color.getHex()).toBe(color);
  expect(layer.bounds().isEmpty()).toBe(false);
  layer.update(bodies, [pose], false);
  expect(layer.group.visible).toBe(false);
  layer.update(bodies, [], true);
  expect(mesh.visible).toBe(false);
  expect(layer.bounds().isEmpty()).toBe(true);
  layer.update(bodies, [{ ...pose, name: 'stale identity' }], true);
  expect(mesh.visible).toBe(false);
  layer.dispose();
  expect(layer.group.children).toHaveLength(0);
});
