# Public bounded particle previews (MPM1)

These HTTP endpoints are independent of Studio, ACP agents, MCP and any LLM. They
read immutable local inputs/results. Sampling affects display only; submitting,
solving, result storage and optional exports retain the complete numerical data.

| Endpoint | Content | Coordinates |
| --- | --- | --- |
| `GET /v1/particle-sets/{id}/preview?max_points=200000` | Initial explicit particles | Source geometry units |
| `GET /v1/validations/{id}/particles?format=binary` | Initial explicit or uniform-box particles; no solve | Corresponding model units (uniform YAML: metres) |
| `GET /v1/jobs/{id}/frames/{index}?format=binary&phase=all&max_points=200000` | Real result frame | Metres |

The same ownership checks as the JSON endpoints apply. Result previews require
a completed job. `phase` accepts a phase present in the result manifest, or
`all`. The SDK exposes `particle_preview`, `validation_preview` and
`frame_preview`, returning bytes. Existing JSON clients continue to work.

## Wire layout

Content-Type: `application/vnd.mpm.pointcloud`. All numeric arrays are little
endian, four-byte aligned. No compression-specific browser library is required.

1. Four ASCII bytes `MPM1`.
2. One unsigned 32-bit integer: padded UTF-8 JSON header length.
3. JSON header followed by ASCII spaces to a multiple of four bytes.
4. `count * 3` float32 coordinates, interleaved XYZ.
5. `count` uint32 source IDs. For combined phases these use offsets in manifest
   phase order; selecting one phase returns that phase's original IDs.
6. `count` float32 values for each name in the header's `fields`, in that order.

Header properties:

```json
{
  "version": 1,
  "count": 200000,
  "total_points": 10000000,
  "bounding_box": [[0, 0, 0], [1, 1, 1]],
  "time": 0.1,
  "time_unit": "s",
  "fields": ["pressure"],
  "field_ranges": {"pressure": [-10, 1000]},
  "sampled": true,
  "sampling": "deterministic-permutation",
  "frame_index": 20
}
```

Initial previews may have `time: null`, no `frame_index`, and no scalar fields.
`count` is the display count. `total_points` is the source count.
Bounds and scalar ranges cover
**all** source particles, including extrema outside the sample. Missing fields
are omitted, never synthesized. Combined phases expose only shared fields.
Vector magnitudes retain the solver's units.

## Resource and extension contract

- Display budget: 200,000 points; the service clamps larger requests. Uniform
  input previews use at most 100,000 points per enabled phase without allocating
  a full Cartesian grid. Source IDs remain stable for the same immutable input.
- Deterministic dispersed ordering lets a renderer reduce its draw range while
  moving, then restore the same preview.
- The service uses a 64 MiB LRU, file signatures, one in-flight read per key and
  one large NPZ inflation at a time. Heavy numerical reads do not hold the job
  state lock. Coordinate/scalar validation uses bounded chunks; NPZ still
  requires inflating one original array at a time.
- Studio has a separate 24 MiB frame cache and decodes typed-array views without
  copying coordinates into JSON objects. Abort and timeout behavior belongs to
  the client, and does not cancel a numerical job.
- Scalar fields use the names, labels, units and ranges declared by the result
  metadata. Public adapters derive scalar components from that metadata; legacy
  source adapters may extend `result_frames.FIELD_SOURCES`. Renderers validate
  unique nonempty field names and the complete ordered float32 payload, without
  a fixed list of physical field names. A future transport with different array
  structure must use a new version/magic. Unknown versions are rejected rather
  than guessed.
- Use the file endpoints to export full results.

Validation: `python -m pytest -q test_pointcloud.py test_input_preview.py test_result_metadata.py test_result_frames.py test_api_http.py`.
