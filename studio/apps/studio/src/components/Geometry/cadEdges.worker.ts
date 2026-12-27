import { BufferAttribute, BufferGeometry, EdgesGeometry } from 'three';

self.onmessage = ({ data }: MessageEvent<{ positions: Float32Array; indices: Uint32Array }>) => {
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new BufferAttribute(data.positions, 3));
  geometry.setIndex(new BufferAttribute(data.indices, 1));
  const edges = new EdgesGeometry(geometry, 22);
  const positions = edges.getAttribute('position').array;
  self.postMessage(positions, { transfer: [positions.buffer] });
};
