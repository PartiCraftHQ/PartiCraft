import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { cloudFromPoints, estimateParticleRadius, ParticleCloudLayer } from './ParticleCloudLayer';
import { decodePointCloud } from './pointCloud';
import { fieldRange } from './viewerColors';

function cube(n: number, scale = 1, offset = 0) {
  return Array.from({ length: n * n * n }, (_, i) => ({
    particle_id: i,
    position: [
      ((i % n) / (n - 1)) * scale + offset,
      ((Math.floor(i / n) % n) / (n - 1)) * scale + offset,
      (Math.floor(i / n / n) / (n - 1)) * scale + offset,
    ],
    pressure: i,
  }));
}
const radius = (layer: ParticleCloudLayer) =>
  (layer.mesh.material as THREE.ShaderMaterial).uniforms.radius.value as number;
describe('full point cloud rendering', () => {
  it('sizes sparse particles larger, sets diameter to 0.8x gap-filling spacing, and preserves camera-independent physical scale', () => {
    const sparse = new ParticleCloudLayer(cloudFromPoints(cube(5))),
      dense = new ParticleCloudLayer(cloudFromPoints(cube(12))),
      scaled = new ParticleCloudLayer(cloudFromPoints(cube(5, 2, 3)));
    expect(radius(sparse)).toBeGreaterThan(radius(dense));
    expect(radius(scaled)).toBeCloseTo(radius(sparse) * 2);
    // cube(5) has grid spacing d = 1 / 4 = 0.25; 0.8x gap-filling diameter => radius = 0.4 * d = 0.10
    expect(radius(sparse)).toBeCloseTo(0.1, 4);
    // Large ordered cloud (> 4096 points) should still detect true adjacent spacing via local window
    const large = cloudFromPoints(cube(20)); // 8000 points, spacing d = 1 / 19
    expect(estimateParticleRadius(large)).toBeCloseTo((1 / 19) * 0.4, 4);
  });
  it('reuses field buffers and draws every particle without a sampling index', () => {
    const cloud = cloudFromPoints(cube(35)),
      layer = new ParticleCloudLayer(cloud),
      attribute = layer.mesh.geometry.getAttribute('value');
    layer.setField('pressure', cloud.ranges.pressure);
    layer.setField(undefined, null);
    layer.setField('pressure', cloud.ranges.pressure);
    expect(layer.mesh.geometry.getAttribute('value')).toBe(attribute);
    expect(layer.mesh.geometry.index).toBeNull();
    expect(layer.mesh.geometry.drawRange.count).toBe(cloud.count);
  });
  it('handles field extrema beyond the JavaScript function argument limit', () => {
    const count = 200_001;
    const points = Array.from({ length: count }, (_, i) => ({
      particle_id: i,
      position: [i, 0, 0],
      pressure: i,
    }));
    expect(fieldRange(points, 'pressure')).toEqual([0, count - 1]);
    expect(cloudFromPoints(points).count).toBe(count);
  });
  it('rejects malformed or oversized binary previews before allocating arrays', () => {
    expect(() => decodePointCloud(new ArrayBuffer(5))).toThrow('无效');
    const bytes = new ArrayBuffer(8);
    new DataView(bytes).setUint32(0, 0x314d504d, true);
    new DataView(bytes).setUint32(4, 0x40000000, true);
    expect(() => decodePointCloud(bytes)).toThrow('无效');
  });
});

function publicPacket(names: string[], frameIndex = 0, overrides: Record<string, unknown> = {}) {
  const header = {
    version: 1,
    count: 2,
    total_points: 2,
    bounding_box: [
      [0, 0, 0],
      [1, 1, 1],
    ],
    fields: names,
    field_ranges: Object.fromEntries(names.map((key, i) => [key, [-i - 1, i + 1]])),
    frame_index: frameIndex,
    time: frameIndex * 0.01,
    ...overrides,
  };
  const encoded = new TextEncoder().encode(JSON.stringify(header));
  const size = Math.ceil(encoded.length / 4) * 4;
  const buffer = new ArrayBuffer(8 + size + 2 * (16 + 4 * names.length));
  const view = new DataView(buffer);
  view.setUint32(0, 0x314d504d, true);
  view.setUint32(4, size, true);
  new Uint8Array(buffer, 8, size).fill(32);
  new Uint8Array(buffer, 8, encoded.length).set(encoded);
  new Float32Array(buffer, 8 + size, 6).set([0, 0, 0, 1, 1, 1]);
  new Uint32Array(buffer, 8 + size + 24, 2).set([0, 1]);
  names.forEach((_key, i) =>
    new Float32Array(buffer, 8 + size + 32 + i * 8, 2).set([-i - 1, i + 1])
  );
  return buffer;
}

describe('descriptor-defined MPM1 scalar fields', () => {
  const names: string[] = [
    'solid.displacement__component_0',
    'solid.displacement__component_1',
    'solid.displacement__component_2',
    'solid.displacement_magnitude',
    'solid.position__component_0',
    'solid.position__component_1',
    'solid.position__component_2',
    'solid.reference_position__component_0',
    'solid.reference_position__component_1',
    'solid.reference_position__component_2',
    'solid.strain__component_0',
    'solid.strain__component_1',
    'solid.strain__component_2',
    'solid.strain__component_3',
    'solid.strain__component_4',
    'solid.strain__component_5',
    'solid.stress__component_0',
    'solid.stress__component_1',
    'solid.stress__component_2',
    'solid.stress__component_3',
    'solid.stress__component_4',
    'solid.stress__component_5',
    'solid.velocity__component_0',
    'solid.velocity__component_1',
    'solid.velocity__component_2',
    'solid.velocity_magnitude',
    'solid.volume',
  ];
  it('decodes every public component and range without a renderer field-name list', () => {
    const buffer = publicPacket(names, 45);
    const cloud = decodePointCloud(buffer);
    expect(Object.keys(cloud.fields)).toEqual(names);
    expect(cloud.count).toBe(2);
    expect(cloud.totalCount).toBe(2);
    expect(cloud.frameIndex).toBe(45);
    names.forEach((name, i) => {
      expect([...cloud.fields[name]]).toEqual([-i - 1, i + 1]);
      expect(cloud.ranges[name]).toEqual([-i - 1, i + 1]);
      expect(cloud.fields[name].buffer).toBe(buffer);
    });
  });
  it('continues to accept the historical field names and source IDs', () => {
    const cloud = decodePointCloud(publicPacket(['pressure', 'velocity_magnitude']));
    expect([...cloud.fields.pressure]).toEqual([-1, 1]);
    expect([...cloud.ids]).toEqual([0, 1]);
  });
  it.each([
    { version: 2 },
    { count: -1 },
    { count: 1.5 },
    { fields: ['pressure', 7] },
    { fields: ['pressure', ''] },
    { fields: ['pressure', 'pressure'] },
    { total_points: -1 },
    { total_points: 1 },
    { total_points: 2.5 },
    { sampled: 'yes' },
    { sampled: false, total_points: 10 },
  ])('rejects malformed headers without dropping scalar arrays: %j', (overrides) => {
    expect(() =>
      decodePointCloud(publicPacket(['pressure', 'velocity_magnitude'], 0, overrides))
    ).toThrow('无效');
  });
  it('rejects a truncated payload instead of displaying partial field values', () => {
    const buffer = publicPacket(names);
    expect(() => decodePointCloud(buffer.slice(0, -4))).toThrow('无效');
  });
  it('stores arbitrary scalar names without mutating the field map prototype', () => {
    const cloud = decodePointCloud(publicPacket(['__proto__', 'constructor']));
    expect(Object.getPrototypeOf(cloud.fields)).toBeNull();
    expect([...cloud.fields.__proto__]).toEqual([-1, 1]);
  });
  it.each([10, null])('preserves sampled counts and full field ranges: %s', (total) => {
    const cloud = decodePointCloud(
      publicPacket(['pressure'], 3, {
        total_points: total,
        sampled: true,
        field_ranges_scope: 'full',
      })
    );
    expect(cloud.count).toBe(2);
    expect(cloud.totalCount).toBe(total);
    expect(cloud.sampled).toBe(true);
    expect(cloud.fieldRangeScope).toBe('full');
    expect(cloud.time).toBe(0.03);
  });
  it('renders absent material fields as neutral without sending NaN to the shader', () => {
    const cloud = decodePointCloud(publicPacket(['solid.stress']));
    cloud.fields['solid.stress'][0] = NaN;
    const layer = new ParticleCloudLayer(cloud);
    layer.setField('solid.stress', [-1, 1]);
    expect([...layer.mesh.geometry.getAttribute('value').array]).toEqual([0, 1]);
    expect([...layer.mesh.geometry.getAttribute('fieldPresent').array]).toEqual([0, 1]);
  });
  it('binds finite scalar views without reuploading a constant mask or modifying cached values', () => {
    const cloud = decodePointCloud(publicPacket(['pressure']));
    const layer = new ParticleCloudLayer(cloud);
    const mask = layer.mesh.geometry.getAttribute('fieldPresent') as THREE.BufferAttribute;
    const values = layer.mesh.geometry.getAttribute('value');
    layer.setField('pressure', [-1, 1]);
    const version = mask.version;
    const next = decodePointCloud(publicPacket(['pressure']));
    next.fields.pressure[1] = 2;
    layer.updateCloud(next);
    layer.setField('pressure', [-1, 2]);
    expect(values.array).toBe(next.fields.pressure);
    expect(mask.version).toBe(version);
    layer.updateCloud({ ...next, fields: { pressure: new Float32Array([Infinity, 4]) } });
    layer.setField('pressure', [-1, 4]);
    expect([...mask.array]).toEqual([0, 1]);
    expect([...values.array]).toEqual([0, 4]);
    layer.setField(undefined, null);
    expect([...mask.array]).toEqual([0, 0]);
    expect([...next.fields.pressure]).toEqual([-1, 2]);
    layer.updateCloud(next);
    layer.setField('pressure', [-1, 2]);
    expect([...mask.array]).toEqual([1, 1]);
    expect(values.array).toBe(next.fields.pressure);
  });
});
