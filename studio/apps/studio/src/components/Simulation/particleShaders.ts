/** Shared sphere projection for visible particles, fluid depth and shadow maps. */
export const particleVertex = `
  attribute float value;
  attribute float fieldPresent;
  uniform float radius, pixels;
  uniform bool perspective;
  uniform bool clipEnabled;
  uniform vec4 clipPlane;
  varying vec3 centerView;
  varying float scalar;
  varying float present;
  void main() {
    if (clipEnabled) {
      vec4 worldPos = modelMatrix * vec4(position, 1.);
      if (dot(worldPos.xyz, clipPlane.xyz) + clipPlane.w < 0.) {
        gl_Position = vec4(2., 2., 2., 1.);
        gl_PointSize = 0.;
        centerView = vec3(0.);
        scalar = value;
        present = 0.;
        return;
      }
    }
    vec4 p = modelViewMatrix * vec4(position, 1.);
    centerView = p.xyz; scalar = value; present = fieldPresent;
    gl_Position = projectionMatrix * p;
    gl_PointSize = clamp(2. * radius * pixels * (perspective ? 1./max(.00001, -p.z) : 1.), 1., 256.);
  }`;

export const particleSurface = `
  uniform float radius;
  uniform float depthBias;
  uniform int shape;
  uniform mat4 projectionMatrix;
  varying vec3 centerView;
  varying float scalar;
  varying float present;
  vec3 particleNormal() {
    vec2 xy = gl_PointCoord * 2. - 1.;
    float r = dot(xy, xy);
    if (shape == 0 || shape == 1) {
      if (r > 1.) discard;
      return shape == 0 ? vec3(xy.x, -xy.y, sqrt(max(0., 1. - r))) : vec3(0., 0., 1.);
    }
    if (shape == 3) {
      if (xy.x > 0.72) return normalize(vec3(0.75, 0., 0.66));
      if (xy.x < -0.72) return normalize(vec3(-0.62, 0., 0.78));
      if (xy.y < -0.72) return normalize(vec3(0., 0.82, 0.58));
      if (xy.y > 0.72) return normalize(vec3(0., -0.65, 0.76));
      return normalize(vec3(xy.x * 0.3, -xy.y * 0.3, 1.));
    }
    if (shape == 4) {
      float d = abs(xy.x) + abs(xy.y);
      if (d > 1.) discard;
      return normalize(vec3((xy.x >= 0. ? 1. : -1.) * 0.54, (-xy.y >= 0. ? 1. : -1.) * 0.54, 0.65));
    }
    if (shape == 5) {
      if (r > 1. || r < 0.30) discard;
      float radialDist = sqrt(r);
      float ringPos = (radialDist - 0.77) / 0.23;
      vec2 dir = xy / max(radialDist, 1e-4);
      return normalize(vec3(dir.x * ringPos * 0.58, -dir.y * ringPos * 0.58, sqrt(max(0.18, 1. - clamp(ringPos * ringPos, 0., 1.)))));
    }
    return vec3(0., 0., 1.);
  }
  float particleEdgeFactor() {
    vec2 xy = gl_PointCoord * 2. - 1.;
    if (shape == 0 || shape == 1) return smoothstep(0.68, 0.96, dot(xy, xy));
    if (shape == 4) return smoothstep(0.78, 0.98, abs(xy.x) + abs(xy.y));
    if (shape == 5) {
      float d = sqrt(dot(xy, xy));
      return max(smoothstep(0.86, 0.99, d), 1. - smoothstep(0.55, 0.64, d));
    }
    return smoothstep(0.78, 0.98, max(abs(xy.x), abs(xy.y)));
  }
  float particleDepth(vec3 normal) {
    float zOffset = 0.;
    if (shape == 0) zOffset = normal.z * radius;
    else if (shape == 3) zOffset = normal.z * radius * 0.55;
    else if (shape == 4) zOffset = normal.z * radius * 0.65;
    // Apply any small depth tie-breaker in view space (scaled by radius) instead of
    // post-projection NDC space so perspective depth never saturates to 1.0.
    vec4 p = projectionMatrix * vec4(centerView + vec3(0., 0., zOffset - depthBias * radius), 1.);
    return clamp((p.z / p.w + 1.) * .5, 0., 1.);
  }`;
