"""Streaming rectilinear grid and contained-particle generation, in SI units.

The caller supplies geometry classification. This module neither imports a
solver/CAD application nor substitutes a triangulation or bounding-box test.
Published datasets are immutable; manifest.json is written last.
"""
from __future__ import annotations

from contextlib import ExitStack
import copy
import hashlib
import json
import math
import numbers
from pathlib import Path
import tempfile
import time
import numpy as np

from .axes import validate_axis
from .resources import DEFAULT_DISPLAY_BUDGET, estimate_generation, check_generation_resources
from .units import field_units

SCHEMA_VERSION = "particraft-discretization/v1"


class GenerationCancelled(RuntimeError):
    """The caller requested cancellation; no valid manifest was published."""


def _integer(value, name, minimum=1):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Integral) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


def _check_cancel(cancelled):
    if cancelled is not None and cancelled():
        raise GenerationCancelled("Discretization cancelled")


def uniform_indices(total: int, budget: int | None) -> np.ndarray:
    """Evenly sample global indices, including both ends when budget >= 2."""
    total = _integer(total, "total", 0)
    if budget is None:
        return np.arange(total, dtype=np.int64)
    budget = _integer(budget, "budget", 0)
    count = min(total, budget)
    if not count:
        return np.empty(0, dtype=np.int64)
    if count == 1:
        return np.array([total // 2], dtype=np.int64)
    step, remainder = divmod(total - 1, count - 1)
    index = np.arange(count, dtype=np.int64)
    return index * step + index * remainder // (count - 1)


def grid_wireframe(axes, budget=None):
    """Display edges from saved rectilinear axes; None retains every edge."""
    x, y, z = axes
    nx, ny, nz = (len(a) - 1 for a in axes)
    nnx, nny = nx + 1, ny + 1
    counts = (nx * (ny + 1) * (nz + 1), (nx + 1) * ny * (nz + 1),
              (nx + 1) * (ny + 1) * nz)
    samples = uniform_indices(sum(counts), budget)
    starts = np.empty(len(samples), dtype=np.int64)
    ends = np.empty(len(samples), dtype=np.int64)
    begin = 0
    for direction, count in enumerate(counts):
        mask = (samples >= begin) & (samples < begin + count)
        local = samples[mask] - begin
        dims = (nx, nny, nz + 1) if direction == 0 else ((nnx, ny, nz + 1) if direction == 1 else (nnx, nny, nz))
        ix = local % dims[0]
        iy = (local // dims[0]) % dims[1]
        iz = local // (dims[0] * dims[1])
        starts[mask] = (iz * nny + iy) * nnx + ix
        ends[mask] = starts[mask] + (1, nnx, nnx * nny)[direction]
        begin += count
    node_ids = np.unique(np.r_[starts, ends])
    points = np.column_stack((x[node_ids % nnx], y[(node_ids // nnx) % nny],
                              z[node_ids // (nnx * nny)]))
    edges = np.column_stack((np.searchsorted(node_ids, starts), np.searchsorted(node_ids, ends))).astype(np.int64)
    return points, edges, sum(counts)


def _raw_to_npy(raw, target, dtype, shape, chunk_size, cancelled):
    target.parent.mkdir(parents=True, exist_ok=True)
    result = np.lib.format.open_memmap(target, mode="w+", dtype=dtype, shape=shape)
    width = math.prod(shape[1:])
    with raw.open("rb") as stream:
        for start in range(0, shape[0], chunk_size):
            _check_cancel(cancelled)
            rows = min(chunk_size, shape[0] - start)
            values = np.fromfile(stream, dtype=dtype, count=rows * width)
            if values.size != rows * width:
                raise ValueError("Incomplete temporary particle array")
            result[start:start + rows] = values.reshape((rows,) + shape[1:])
    result.flush()
    del result


def generate_discretization(output_dir, axes, classifier=None, *, source,
                            particles_per_axis=(2, 2, 2), exact_volume=None,
                            chunk_size=65536, preview_points=DEFAULT_DISPLAY_BUDGET,
                            preview_edges=DEFAULT_DISPLAY_BUDGET, prepare_preview=True,
                            progress=None, cancelled=None, method=None,
                            classifier_statistics=None, classifier_uses_sizes=False) -> dict:
    """Write a versioned grid/fill dataset and return its published manifest.

    ``axes`` maps x/y/z to increasing SI node arrays. Candidate cell IDs are
    ``(k*ny+j)*nx+i`` (C order for an array shaped nz,ny,nx). Within each cell,
    subparticle x is also fastest. ``classifier(points_m[N,3])`` returns a bool
    mask. With classifier_uses_sizes it also receives local sizes_m[N,3].
    It is invoked only on bounded chunks. All surviving centers keep
    their local quadrature volume and size; weights are never renormalized to
    force agreement with CAD volume.

    Grid-only mode requires particles_per_axis=None and classifier=None.
    Occupancy counts refer to accepted particle centers, not a guarantee that
    entire background cells lie inside the solid.
    """
    started = time.monotonic()
    classification_s = 0.
    axis_arrays = tuple(validate_axis(axes[name]) for name in ("x", "y", "z"))
    # Publish actual fitted/graded widths alongside the node arrays. A maximum
    # requested spacing is not necessarily the resulting interval on every axis.
    axis_spacing = {}
    for name, coordinates in zip("xyz", axis_arrays):
        widths = np.diff(coordinates)
        axis_spacing[name] = dict(minimum=float(widths.min()), maximum=float(widths.max()))
    counts = tuple(len(a) - 1 for a in axis_arrays)
    cells = math.prod(counts)
    nodes = math.prod(n + 1 for n in counts)
    if max(cells, nodes) > np.iinfo(np.int64).max:
        raise OverflowError("Grid indices exceed the int64 storage format")
    chunk_size = _integer(chunk_size, "chunk_size")
    preview_points = None if preview_points is None else _integer(preview_points, "preview_points", 0)
    preview_edges = None if preview_edges is None else _integer(preview_edges, "preview_edges", 0)
    grid_only = particles_per_axis is None
    if grid_only and classifier is not None:
        raise ValueError("Grid-only mode does not take a classifier")
    if not grid_only:
        if not callable(classifier):
            raise ValueError("Particle filling requires a geometry classifier")
        if len(particles_per_axis) != 3:
            raise ValueError("particles_per_axis must contain three positive integers")
        per_axis = tuple(_integer(v, "particles_per_axis") for v in particles_per_axis)
        ppc = math.prod(per_axis)
        candidate_count = cells * ppc
        if candidate_count > np.iinfo(np.int64).max:
            raise OverflowError("Candidate indices exceed the int64 storage format")
    else:
        per_axis, ppc, candidate_count = None, None, 0
    if not prepare_preview:
        preview_points = preview_edges = 0
    resource_estimate = check_generation_resources(estimate_generation(
        dict(zip('xyz', axis_arrays)), per_axis, chunk_size=chunk_size,
        preview_points=preview_points, preview_edges=preview_edges), output_dir)
    if exact_volume is not None:
        if isinstance(exact_volume, (bool, np.bool_)):
            raise ValueError("exact_volume must be finite and nonnegative")
        exact_volume = float(exact_volume)
        if not math.isfinite(exact_volume) or exact_volume < 0:
            raise ValueError("exact_volume must be finite and nonnegative")
    source = copy.deepcopy(dict(source))
    json.dumps(source, allow_nan=False)
    method = copy.deepcopy(dict(method)) if method is not None else {
        "containment": "not_performed" if grid_only else "caller_supplied"}
    if not grid_only:
        method.setdefault("volume_quadrature", "cell_subdivision_center_rule")
        method.setdefault("volume_renormalized", False)
    json.dumps(method, allow_nan=False)
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if (output / "manifest.json").exists():
        raise FileExistsError("A published discretization must be kept as a separate version")
    _check_cancel(cancelled)

    def emit(phase, **values):
        _check_cancel(cancelled)
        if progress is not None:
            progress(dict(phase=phase, candidate_count=candidate_count, **values))
        _check_cancel(cancelled)

    emit('preflight', resources=resource_estimate)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=output) as temp:
        stage = Path(temp)
        for name, values in zip(("x", "y", "z"), axis_arrays):
            np.save(stage / f"{name}_nodes.npy", values, allow_pickle=False)
        edge_total = resource_estimate['grid_edge_count']
        preview = stage / "preview"
        preview_record = dict(particle_positions=None, particle_ids=None,
                              particle_total_count=0, particle_display_count=0,
                              grid_points=None, grid_edges=None,
                              grid_total_edge_count=edge_total, grid_display_edge_count=0)
        if prepare_preview:
            emit("grid_preview")
            points, edges, _ = grid_wireframe(axis_arrays, preview_edges)
            preview.mkdir()
            np.save(preview / "grid_points.npy", points, allow_pickle=False)
            np.save(preview / "grid_edges.npy", edges, allow_pickle=False)
            preview_record.update(grid_points="preview/grid_points.npy", grid_edges="preview/grid_edges.npy",
                                  grid_display_edge_count=len(edges))
        particle_record = None
        validation = dict(source_exact_volume=exact_volume, represented_volume=None,
                          volume_absolute_error=None, volume_relative_error=None)
        grid_preparation_s = time.monotonic() - started
        if not grid_only:
            specs = {"positions": (np.float64, 3), "volumes": (np.float64, None),
                     "sizes": (np.float64, 3), "cell_ids": (np.int64, None),
                     "active_cell_ids": (np.int64, None), "occupancy_counts": (np.int64, None)}
            raw = {name: stage / (name + ".raw") for name in specs}
            retained = active_count = 0
            volume = compensation = 0.0
            pending_id, pending_count = None, 0
            nx, ny, nz = counts
            px, py, pz = per_axis
            widths = tuple(np.diff(a) for a in axis_arrays)
            with ExitStack() as stack:
                streams = {name: stack.enter_context(path.open("wb")) for name, path in raw.items()}
                for start in range(0, candidate_count, chunk_size):
                    _check_cancel(cancelled)
                    stop = min(start + chunk_size, candidate_count)
                    index = np.arange(start, stop, dtype=np.int64)
                    cell_id, sub = index // ppc, index % ppc
                    ijk = (cell_id % nx, (cell_id // nx) % ny, cell_id // (nx * ny))
                    sub_ijk = (sub % px, (sub // px) % py, sub // (px * py))
                    size = np.column_stack([widths[d][ijk[d]] / per_axis[d] for d in range(3)])
                    position = np.column_stack([axis_arrays[d][ijk[d]] + (sub_ijk[d] + .5) * size[:, d]
                                                for d in range(3)])
                    if (not np.isfinite(position).all() or not np.isfinite(size).all()
                            or np.any(size <= 0)
                            or any(np.any(position[:, d] <= axis_arrays[d][ijk[d]])
                                   or np.any(position[:, d] >= axis_arrays[d][ijk[d] + 1])
                                   for d in range(3))):
                        raise ValueError("Particle centers/sizes cannot be represented inside these float64 cells")
                    classify_started = time.monotonic()
                    mask = np.asarray(classifier(position, size) if classifier_uses_sizes else classifier(position))
                    classification_s += time.monotonic() - classify_started
                    if mask.dtype != np.bool_ or mask.shape != (len(position),):
                        raise ValueError("The classifier must return a boolean mask of length N")
                    _check_cancel(cancelled)
                    accepted_ids = cell_id[mask]
                    local_sizes = size[mask]
                    volumes = np.prod(local_sizes, axis=1)
                    if not np.isfinite(volumes).all() or np.any(volumes <= 0):
                        raise ValueError("Particle volumes must be positive finite float64 values")
                    position[mask].tofile(streams["positions"])
                    volumes.tofile(streams["volumes"])
                    local_sizes.tofile(streams["sizes"])
                    accepted_ids.tofile(streams["cell_ids"])
                    retained += len(accepted_ids)
                    part = float(volumes.sum(dtype=np.float64))
                    adjusted = part - compensation
                    new_volume = volume + adjusted
                    compensation = (new_volume - volume) - adjusted
                    volume = new_volume
                    unique, occupancy = np.unique(accepted_ids, return_counts=True)
                    occupancy = occupancy.astype(np.int64)
                    if len(unique):
                        if pending_id is not None:
                            if unique[0] == pending_id:
                                occupancy[0] += pending_count
                            else:
                                np.array([pending_id], dtype=np.int64).tofile(streams["active_cell_ids"])
                                np.array([pending_count], dtype=np.int64).tofile(streams["occupancy_counts"])
                                active_count += 1
                        unique[:-1].tofile(streams["active_cell_ids"])
                        occupancy[:-1].tofile(streams["occupancy_counts"])
                        active_count += max(0, len(unique) - 1)
                        pending_id, pending_count = int(unique[-1]), int(occupancy[-1])
                    emit("classify", candidates_done=stop, accepted_count=retained)
                if pending_id is not None:
                    np.array([pending_id], dtype=np.int64).tofile(streams["active_cell_ids"])
                    np.array([pending_count], dtype=np.int64).tofile(streams["occupancy_counts"])
                    active_count += 1
            emit("write", candidates_done=candidate_count, accepted_count=retained)
            for name, (dtype, columns) in specs.items():
                length = active_count if name in ("active_cell_ids", "occupancy_counts") else retained
                if columns is None:
                    shape: tuple[int, ...] = (length,)
                else:
                    shape = (length, columns)
                _raw_to_npy(raw[name], stage / (name + ".npy"), dtype, shape, chunk_size, cancelled)
                raw[name].unlink()
            preview_record['particle_total_count'] = retained
            if prepare_preview:
                ids = uniform_indices(retained, preview_points)
                full = np.load(stage / "positions.npy", mmap_mode="r", allow_pickle=False)
                np.save(preview / "particle_positions.npy", np.asarray(full[ids]), allow_pickle=False)
                del full
                np.save(preview / "particle_ids.npy", ids, allow_pickle=False)
                preview_record.update(particle_positions="preview/particle_positions.npy", particle_ids="preview/particle_ids.npy",
                                      particle_display_count=len(ids))
            validation.update(represented_volume=volume,
                              volume_absolute_error=None if exact_volume is None else abs(volume - exact_volume),
                              volume_relative_error=None if exact_volume in (None, 0) else abs(volume - exact_volume) / exact_volume)
            particle_record = dict(positions="positions.npy", volumes="volumes.npy", sizes="sizes.npy",
                                   cell_ids="cell_ids.npy", count=retained, candidate_count=candidate_count,
                                   particles_per_axis=list(per_axis), active_cell_ids="active_cell_ids.npy",
                                   occupancy_counts="occupancy_counts.npy", active_cell_count=active_count,
                                   occupancy_basis="retained_particle_centers", represented_volume=volume,
                                   quadrature="cell_subdivision_center_rule_without_volume_renormalization")
        # Content identity is separate from analysis binding and downstream
        # consumption. Hash the complete arrays, not display samples or counts.
        artifacts = {}
        for path in sorted(stage.glob('*.npy')):
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
            artifacts[path.name] = dict(sha256=digest.hexdigest(), bytes=path.stat().st_size)
        timings = dict(grid_preparation_s=grid_preparation_s, classification_s=classification_s,
                       generation_before_publish_s=time.monotonic() - started)
        if classifier_statistics is not None:
            timings['classifier'] = classifier_statistics()
        if not prepare_preview:
            preview_record['sampling'] = 'none'
        elif (preview_record['grid_display_edge_count'] == edge_total
                and preview_record['particle_display_count'] == preview_record['particle_total_count']):
            preview_record['sampling'] = 'all'
        else:
            preview_record['sampling'] = 'uniform_global_index'
        manifest = dict(schema_version=SCHEMA_VERSION, units="m", field_units=field_units(), source=source, method=method,
                        resource_estimate=resource_estimate,
                        artifact_identity=artifacts, timings=timings,
                        dataset_role='independent_discretization',
                        grid=dict(kind="rectilinear", axes={n: f"{n}_nodes.npy" for n in ("x", "y", "z")},
                                  cell_counts=list(counts), cell_count=cells, node_count=nodes,
                                  bounds=[[float(a[0]) for a in axis_arrays], [float(a[-1]) for a in axis_arrays]],
                                  axis_spacing_m=axis_spacing,
                                  index_order="x-fastest; C-order array shape (nz,ny,nx)"),
                        particles=particle_record, preview=preview_record, validation=validation)
        payload = json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        emit("publish", candidates_done=candidate_count,
             accepted_count=0 if particle_record is None else particle_record["count"])
        # Refuse collisions instead of overwriting earlier/user-produced arrays.
        files = [p for p in stage.rglob("*") if p.is_file()]
        for path in files:
            if (output / path.relative_to(stage)).exists():
                raise FileExistsError(f"Output already exists: {path.relative_to(stage)}")
        for path in files:
            _check_cancel(cancelled)
            target = output / path.relative_to(stage)
            target.parent.mkdir(parents=True, exist_ok=True)
            path.replace(target)
        _check_cancel(cancelled)
        temporary_manifest = stage / "manifest.json"
        temporary_manifest.write_text(payload, encoding="utf-8", newline="\n")
        temporary_manifest.replace(output / "manifest.json")
    return manifest
