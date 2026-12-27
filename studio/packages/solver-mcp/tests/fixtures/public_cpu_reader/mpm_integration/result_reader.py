"""Public CPU readers for original results, with explicit provenance.

No preview requests, CUDA imports or numerical implementation dependencies.
NPZ samples are loaded one frame at a time; CSV is read in bounded row chunks.
"""
from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import tempfile
import uuid

import numpy as np


def _sha(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def _names(fields, available):
    names = list(available) if fields is None else ([fields] if isinstance(fields, str) else list(fields))
    missing = set(names).difference(available)
    if missing:
        raise KeyError("Unavailable fields: " + ", ".join(sorted(missing)))
    return names


def _in_time(value, time_range):
    if time_range is None:
        return True
    if value is None:
        raise ValueError("Time filter requested for data without a time coordinate")
    lower, upper = time_range
    return (lower is None or value >= lower) and (upper is None or value <= upper)


class ResultReader:
    """Read immutable ResultManifest assets or a native output directory.

    ``artifact_paths`` maps artifact IDs (or display names) to local files. If a
    manifest filename is supplied, original assets may also live relative to it.
    Every resolved asset is SHA256 checked. A remote client downloads originals
    into a content-addressed cache, never reduced previews.
    """

    def __init__(self, manifest, *, client=None, workspace=None, cache=None, artifact_paths=None):
        self.root = None
        if isinstance(manifest, (str, Path)):
            path = Path(manifest).resolve()
            self.root = path.parent
            manifest = json.loads(path.read_text(encoding="utf-8"))
        self.manifest = copy.deepcopy(manifest)
        self.client, self.workspace = client, workspace
        self._temporary = tempfile.TemporaryDirectory(prefix="mpm-results-") if cache is None else None
        self.cache = Path(cache if cache is not None else self._temporary.name).resolve()
        self.cache.mkdir(parents=True, exist_ok=True)
        self._paths = {str(k): Path(v).resolve() for k, v in (artifact_paths or {}).items()}
        self._artifacts = {a["artifact_id"]: a for a in self.manifest.get("artifacts", [])}
        self._datasets = {d["id"]: d for d in self.manifest.get("datasets", [])}
        if len(self._artifacts) != len(self.manifest.get("artifacts", [])) or len(self._datasets) != len(self.manifest.get("datasets", [])):
            raise ValueError("Manifest contains duplicate dataset or artifact IDs")

    @classmethod
    def from_manifest(cls, manifest, **kwargs):
        return cls(manifest, **kwargs)

    @classmethod
    def from_job(cls, client, job_id, workspace, *, revision=None, cache=None):
        return cls(client.results(job_id, workspace, revision), client=client, workspace=workspace, cache=cache)

    @classmethod
    def from_output(cls, output, *, phase=None, cache=None):
        """Index native files without claiming a complete service job.

        Unprefixed frames use dataset ``particles`` unless phase is supplied.
        ``solid_x``/``water_x`` frames identify their phases directly. IDs are
        sample-local; saved rows may already be output-strided by the solver.
        """
        output = Path(output).resolve()
        if not output.is_dir():
            raise FileNotFoundError(output)
        artifacts, paths, datasets = [], {}, {}
        for path in sorted(p for p in output.rglob("*") if p.is_file() and not p.is_symlink()):
            relative = path.relative_to(output).as_posix()
            digest = _sha(path)
            artifact = {"artifact_id": "local-" + hashlib.sha256(relative.encode()).hexdigest(),
                        "sha256": digest, "size_bytes": path.stat().st_size,
                        "display_name": relative, "role": "native_result",
                        "media_type": {".npz": "application/x-npz", ".csv": "text/csv", ".json": "application/json"}.get(path.suffix, "application/octet-stream")}
            artifacts.append(artifact)
            paths[artifact["artifact_id"]] = path
        for artifact in artifacts:
            path = paths[artifact["artifact_id"]]
            ref = {k: artifact[k] for k in ("artifact_id", "sha256")}
            if path.parent == output and path.name.startswith("frame_") and path.suffix == ".npz":
                with np.load(path, allow_pickle=False) as data:
                    phases = [(p, p + "_") for p in ("solid", "water") if p + "_x" in data.files]
                    if not phases and "x" in data.files:
                        phases = [(phase or "particles", "")]
                    for label, prefix in phases:
                        count = len(data[prefix + "x"])
                        discovered = {}
                        for key in data.files:
                            if prefix and not key.startswith(prefix):
                                continue
                            if key in {"body_names", "body_center", "rigid_rotation", "time"} or key.startswith("mac_"):
                                continue
                            array = data[key]
                            if array.dtype.kind not in "biuf" or not array.ndim or len(array) != count:
                                continue
                            native = key[len(prefix):]
                            name = {"x": "position", "x0": "reference_position", "v": "velocity", "displacement": "displacement_magnitude"}.get(native, native)
                            discovered[label + "." + name] = {"id": label + "." + name,
                                "data_type": str(array.dtype), "shape": list(array.shape[1:]),
                                "semantics": {"source_key": key, "entity_identity": "sample-local saved-array row; not a global particle id"}}
                        dataset = datasets.setdefault(label, {"id": label, "fields": {}, "sample_index": {"inline": []}})
                        dataset["fields"].update(discovered)
                        topology = hashlib.sha256(data[prefix + "x"].tobytes()).hexdigest()
                        dataset["sample_index"]["inline"].append({"id": path.stem,
                            "coordinates": {"time": float(data["time"])}, "topology_revision": topology,
                            "field_ids": list(discovered), "representations": [{"format_id": "mpm.native.npz",
                                "format_version": "1.0.0", "artifact": ref, "lossy": False,
                                "metadata": {"phase": label, "coupled": bool(prefix), "entity_count": count}}]})
            elif path.suffix == ".npz":
                # Additional saved arrays (MAC fields, contact constraints,
                # geometry bundles) remain accessible without particle rules.
                with np.load(path, allow_pickle=False) as data:
                    label = re.sub(r"_\d+$", "", path.relative_to(output).with_suffix("").as_posix())
                    fields = {label + "." + key: {"id": label + "." + key,
                        "semantics": {"source_key": key}} for key in data.files}
                    dataset = datasets.setdefault(label, {"id": label, "fields": {}, "sample_index": {"inline": []}})
                    dataset["fields"].update(fields)
                    time_key = next((k for k in ("time_end_s", "time") if k in data.files), None)
                    coordinates = {"time": float(data[time_key])} if time_key else {}
                    dataset["sample_index"]["inline"].append({"id": path.stem, "field_ids": list(fields),
                        "coordinates": coordinates, "representations": [{"format_id": "mpm.native-arrays.npz",
                            "artifact": ref, "lossy": False, "metadata": {"entity_identity": "native array-defined; no persistent ids inferred"}}]})
            elif path.suffix == ".csv":
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    header = next(csv.reader(stream), [])
                label = path.relative_to(output).with_suffix("").as_posix()
                datasets[label] = {"id": label, "fields": {n: {"id": n, "semantics": {"source_column": n}} for n in header},
                    "sample_index": {"inline": [{"id": "table", "field_ids": header,
                        "coordinates": {}, "representations": [{"format_id": "mpm.history.csv" if label == "history" else "mpm.native.csv",
                            "artifact": ref, "lossy": False, "metadata": {"table_scope": "full",
                                "time_column": "time" if "time" in header else ("time_end_s" if "time_end_s" in header else None)}}]}]}}
        for d in datasets.values():
            d["fields"] = list(d["fields"].values())
            d["sample_index"]["count"] = len(d["sample_index"]["inline"])
        manifest = {"datasets": list(datasets.values()), "artifacts": artifacts,
                    "complete": False, "provenance": {"source": "local-native-output", "directory": str(output),
                        "completeness": "Only saved files indexed; solver completion not inferred"}}
        manifest["revision"] = hashlib.sha256(_json(manifest)).hexdigest()
        return cls(manifest, cache=cache, artifact_paths=paths)

    def close(self):
        if self._temporary is not None:
            self._temporary.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def summary(self):
        return {"revision": self.manifest.get("revision"), "complete": self.manifest.get("complete"),
                "datasets": [{"id": d["id"], "fields": [f["id"] for f in d.get("fields", [])],
                    "sample_count": d.get("sample_index", {}).get("count")} for d in self._datasets.values()],
                "artifact_count": len(self._artifacts)}

    def datasets(self):
        return copy.deepcopy(list(self._datasets.values()))

    def _dataset(self, dataset):
        if dataset not in self._datasets:
            raise KeyError("Unknown dataset: " + str(dataset))
        return self._datasets[dataset]

    def fields(self, dataset):
        return copy.deepcopy(self._dataset(dataset).get("fields", []))

    def artifact_path(self, reference):
        key = reference if isinstance(reference, str) else reference["artifact_id"]
        info = dict(self._artifacts.get(key, {}))
        if isinstance(reference, dict):
            if "sha256" in info and info["sha256"] != reference.get("sha256", info["sha256"]):
                raise ValueError("Artifact reference disagrees with manifest digest: " + key)
            info.update(reference)
        if "sha256" not in info:
            if self.client is None:
                raise KeyError("No digest/metadata for artifact: " + key)
            info = self.client.artifact(key, self.workspace)
        digest = info["sha256"]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Invalid SHA256 for artifact: " + key)
        path = self._paths.get(key, self._paths.get(info.get("display_name")))
        if path is None and self.root is not None and info.get("display_name"):
            candidate = (self.root / info["display_name"]).resolve()
            if candidate.is_relative_to(self.root) and candidate.is_file():
                path = candidate
        if path is None:
            path = self.cache / digest
            if not path.exists():
                if self.client is None:
                    raise FileNotFoundError("Original asset unavailable locally: " + key)
                self.client.download(key, path, self.workspace, sha256=digest, size_bytes=info.get("size_bytes"))
        if not path.is_file() or _sha(path) != digest:
            raise ValueError("Original artifact SHA256 mismatch: " + key)
        if "size_bytes" in info and path.stat().st_size != info["size_bytes"]:
            raise ValueError("Original artifact size mismatch: " + key)
        return path

    def samples(self, dataset, *, time_range=None):
        index = self._dataset(dataset)["sample_index"]
        samples = index.get("inline", [])
        if "artifact" in index:
            samples = json.loads(self.artifact_path(index["artifact"]).read_text(encoding="utf-8"))["samples"]
        if index.get("count", len(samples)) != len(samples):
            raise ValueError("Incomplete sample index; refusing to treat inline preview as complete")
        return copy.deepcopy([s for s in samples if _in_time(s.get("coordinates", {}).get("time"), time_range)])

    def _sample(self, dataset, sample_id):
        found = [s for s in self.samples(dataset) if s["id"] == sample_id]
        if len(found) != 1:
            raise KeyError("Unknown or ambiguous sample: " + str(sample_id))
        return found[0]

    @staticmethod
    def _representation(sample, suffix):
        matches = [r for r in sample["representations"] if r["format_id"].endswith(suffix) and not r.get("lossy", False)]
        if not matches:
            raise ValueError("No lossless " + suffix + " representation for sample " + sample["id"])
        return matches[0]

    @staticmethod
    def _npz_field(source, name, specs, *, phase, prefix, default_key):
        """Resolve a declared field while native-key requests keep saved values."""
        semantics = specs.get(name, {}).get("semantics", {})
        key = semantics.get("source_key", default_key)
        if key not in source.files:
            raise KeyError("Native array was not saved: " + str(key))
        value = source[key]
        if name == phase + ".displacement" and semantics.get("derivation"):
            reference = specs.get(phase + ".reference_position", {}).get("semantics", {})
            reference_key = reference.get("source_key", prefix + "x0")
            if reference_key not in source.files:
                raise KeyError("Native reference array was not saved: " + str(reference_key))
            value = value - source[reference_key]
        elif name == phase + ".velocity_magnitude" and semantics.get("derivation"):
            value = np.linalg.norm(value, axis=1)
        return value

    def arrays(self, dataset, sample_id, *, fields=None):
        """Return saved arrays by native key or explicit manifest field ID.

        VTU defaults to all sample manifest IDs, preserving coordinates and every
        PointData array even when native names collide. NPZ keeps native keys;
        explicit manifest IDs include their declared displacement/speed derivation.
        """
        sample = self._sample(dataset, sample_id)
        vtu = next((r for r in sample["representations"] if r["format_id"] == "mpm.native.vtu" and not r.get("lossy", False)), None)
        if vtu is not None:
            from .vtu_reader import read_points
            positions, native = read_points(self.artifact_path(vtu["artifact"]))
            source = {"Points": positions, **native}
            specs = {f["id"]: f["semantics"] for f in self.fields(dataset) if f["id"] in sample["field_ids"]}
            names = list(specs) if fields is None else ([fields] if isinstance(fields, str) else list(fields))
            result = {}
            for name in names:
                spec = specs.get(name, {})
                key = spec.get("source_key", name)
                if spec.get("source_association") == "Points":
                    result[name] = positions.copy()
                    continue
                if key not in source:
                    raise KeyError("Native array was not saved: " + str(key))
                result[name] = source[key].copy()
            return result
        representation = self._representation(sample, ".npz")
        metadata = representation.get("metadata", {})
        phase = metadata.get("phase", dataset)
        prefix = phase + "_" if metadata.get("coupled") else ""
        with np.load(self.artifact_path(representation["artifact"]), allow_pickle=False) as source:
            specs = {f["id"]: f for f in self.fields(dataset)}
            names = list(source.files) if fields is None else ([fields] if isinstance(fields, str) else list(fields))
            return {name: self._npz_field(source, name, specs, phase=phase,
                        prefix=prefix, default_key=name).copy() for name in names}

    def particles(self, dataset, sample_id, *, fields=None, body_id=None):
        sample = self._sample(dataset, sample_id)
        vtu = next((r for r in sample["representations"] if r["format_id"] == "mpm.native.vtu" and not r.get("lossy", False)), None)
        if vtu is not None:
            from .vtu_reader import field_arrays
            specs = {f["id"]: f for f in self.fields(dataset) if f["id"] in sample["field_ids"]}
            names = _names(fields, specs)
            positions, values = field_arrays(self.artifact_path(vtu["artifact"]), list(specs.values()))
            ids = np.arange(len(positions), dtype=np.int64)
            mask = np.ones(len(ids), dtype=bool)
            if body_id is not None:
                key = dataset + ".body_id"
                if key not in values:
                    raise KeyError("body_id was not saved for this point sample")
                mask = np.isin(values[key], np.atleast_1d(body_id))
            native_id = values.get(dataset + ".particle_id")
            return {"dataset_id": dataset, "sample_id": sample_id, "coordinates": copy.deepcopy(sample.get("coordinates", {})),
                "topology_revision": sample.get("topology_revision"), "entity_ids": ids[mask],
                "entity_id_scope": "saved VTU point row within this sample/topology; native particle_id remains separate",
                "native_entity_ids": native_id[mask].copy() if native_id is not None and native_id.ndim == 1 and native_id.dtype.kind in "iu" else None,
                "fields": {name: values[name][mask].copy() for name in names},
                "field_metadata": [copy.deepcopy(specs[n]) for n in names], "source_artifact": copy.deepcopy(vtu["artifact"])}
        representation = self._representation(sample, ".npz")
        if representation["format_id"] != "mpm.native.npz":
            raise ValueError("This dataset is not a native particle sample; use arrays()")
        specs = {f["id"]: f for f in self.fields(dataset)}
        names = _names(fields, sample.get("field_ids", specs))
        metadata = representation.get("metadata", {})
        phase = metadata.get("phase", dataset)
        prefix = phase + "_" if metadata.get("coupled") else ""
        with np.load(self.artifact_path(representation["artifact"]), allow_pickle=False) as source:
            count = len(source[prefix + "x"])
            ids = np.arange(count, dtype=np.int64)
            mask = np.ones(count, dtype=bool)
            if body_id is not None:
                body_key = prefix + "body_id"
                if body_key not in source.files:
                    raise KeyError("body_id was not saved for this particle sample")
                mask = np.isin(source[body_key], np.atleast_1d(body_id))
            arrays = {}
            for name in names:
                value = self._npz_field(source, name, specs, phase=phase,
                    prefix=prefix, default_key=prefix + name.split(".")[-1])
                if not value.ndim or len(value) != count:
                    raise ValueError("Field is not particle-associated: " + name)
                arrays[name] = value[mask].copy()
        return {"dataset_id": dataset, "sample_id": sample_id, "coordinates": copy.deepcopy(sample.get("coordinates", {})),
                "topology_revision": sample.get("topology_revision"), "entity_ids": ids[mask],
                "entity_id_scope": "saved-array row within this sample/topology; not a persistent global particle id",
                "fields": arrays, "field_metadata": [copy.deepcopy(specs[n]) for n in names if n in specs],
                "source_artifact": copy.deepcopy(representation["artifact"])}

    def iter_particles(self, dataset, *, fields=None, body_id=None, time_range=None):
        for sample in self.samples(dataset, time_range=time_range):
            yield self.particles(dataset, sample["id"], fields=fields, body_id=body_id)

    def iter_table(self, dataset="history", *, fields=None, time_range=None, chunk_size=65536):
        """Yield CSV column dictionaries, preserving native names/types.

        Empty numeric cells become NaN. Columns containing text remain strings.
        Time bounds are inclusive. Each original CSV is opened once even if the
        manifest indexes every row as a separate sample.
        """
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        specs = {f["id"]: f for f in self.fields(dataset)}
        # Time is frequently an axis, not an advertised history field.
        available = dict(specs)
        available.setdefault("time", {"id": "time", "semantics": {"source_column": "time"}})
        names = _names(fields, specs if fields is None else available)
        sources = {}
        for sample in self.samples(dataset):
            representation = self._representation(sample, ".csv")
            key = representation["artifact"]["artifact_id"]
            sources.setdefault(key, {"representation": representation, "rows": set(), "all": False})
            row = representation.get("metadata", {}).get("row")
            if row is None:
                sources[key]["all"] = True
            else:
                sources[key]["rows"].add(row)
        for source in sources.values():
            path = self.artifact_path(source["representation"]["artifact"])
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                columns = {n: available[n].get("semantics", {}).get("source_column", n) for n in names}
                _names(list(columns.values()), reader.fieldnames or [])
                time_column = source["representation"].get("metadata", {}).get("time_column") or "time"
                if time_range is not None and time_column not in (reader.fieldnames or []):
                    raise ValueError("Time filter requested but CSV has no declared time column")
                # Include time when present, even though service history field
                # declarations represent it as an axis rather than a field.
                if time_column in (reader.fieldnames or []) and time_column not in columns.values():
                    columns = {time_column: time_column, **columns}
                chunk = {n: [] for n in columns}
                for index, row in enumerate(reader):
                    if not source["all"] and index not in source["rows"]:
                        continue
                    if not _in_time(float(row[time_column]) if time_column in row else None, time_range):
                        continue
                    for name, column in columns.items():
                        chunk[name].append(row[column])
                    if len(next(iter(chunk.values()), [])) >= chunk_size:
                        yield self._typed(chunk, available)
                        chunk = {n: [] for n in columns}
                if any(chunk.values()):
                    yield self._typed(chunk, available)

    @staticmethod
    def _typed(chunk, specs=None):
        result = {}
        for name, values in chunk.items():
            declared = (specs or {}).get(name, {}).get("data_type", "")
            if declared in {"string", "str", "text"} or declared.startswith(("<U", "|S")):
                result[name] = np.asarray(values, dtype=str)
                continue
            if declared.startswith(("int", "uint")) and all(v != "" for v in values):
                result[name] = np.asarray([int(v) for v in values], dtype=np.dtype(declared))
                continue
            try:
                result[name] = np.asarray([float(v) if v != "" else np.nan for v in values], dtype=np.float64)
            except ValueError:
                result[name] = np.asarray(values, dtype=str)
        return result

    def table(self, dataset="history", *, fields=None, time_range=None):
        chunks = list(self.iter_table(dataset, fields=fields, time_range=time_range))
        if not chunks:
            available = {f["id"] for f in self.fields(dataset)} | {"time"}
            names = _names(fields, available if fields is not None else [f["id"] for f in self.fields(dataset)])
            return {n: np.empty(0) for n in names}
        return {name: np.concatenate([c[name] for c in chunks]) for name in chunks[0]}

    def metadata(self, name="geometry_scene.json"):
        matches = [a for a in self._artifacts.values() if a.get("display_name") == name]
        if len(matches) != 1:
            raise KeyError("Metadata asset missing or ambiguous: " + name)
        return json.loads(self.artifact_path(matches[0]).read_text(encoding="utf-8"))

    def bodies(self):
        """Return saved geometry bodies; IDs belong to that geometry scene."""
        return self.metadata().get("bodies", [])

    def derive(self, path, data, *, parameters=None, script=None, source_artifacts=None, description=None):
        """Write a new CSV/NPZ/JSON plus provenance sidecar; never overwrite.

        Source hashes default to every original artifact in this reader. Supply
        a smaller explicit list when a derivation consumes only selected assets.
        ``script`` is a filename whose exact bytes are hashed, not executed.
        """
        path = Path(path).resolve()
        sidecar = path.with_name(path.name + ".provenance.json")
        if path.exists() or sidecar.exists():
            raise FileExistsError("Derived output or provenance already exists: " + str(path))
        for original in self._paths.values():
            if path == original.resolve() or sidecar == original.resolve():
                raise ValueError("Cannot replace original result assets")
        sources = source_artifacts if source_artifacts is not None else list(self._artifacts.values())
        refs = []
        for source in sources:
            key = source if isinstance(source, str) else source["artifact_id"]
            info = self._artifacts.get(key, source if isinstance(source, dict) else {})
            if "sha256" not in info:
                raise KeyError("Source artifact lacks digest: " + key)
            refs.append({"artifact_id": key, "sha256": info["sha256"]})
        provenance = {"format": "mpm.derived-result-provenance", "version": "1.0.0",
            "manifest_revision": self.manifest.get("revision"), "job_id": self.manifest.get("job_id"),
            "source_artifacts": refs, "parameters": parameters or {}, "description": description,
            "created_at": datetime.now(timezone.utc).isoformat(), "source_provenance": self.manifest.get("provenance", {})}
        if script is not None:
            script = Path(script).resolve()
            provenance["script"] = {"path": str(script), "sha256": _sha(script)}
        _json(provenance)  # Validate before writing any output.
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            if path.suffix == ".npz":
                with temporary.open("xb") as stream:
                    np.savez_compressed(stream, **data)
            elif path.suffix == ".csv":
                columns = {k: np.asarray(v) for k, v in data.items()}
                if not columns or any(v.ndim != 1 for v in columns.values()) or len({len(v) for v in columns.values()}) != 1:
                    raise ValueError("CSV requires equal-length one-dimensional columns")
                with temporary.open("x", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(columns)
                    writer.writerows(zip(*columns.values()))
            elif path.suffix == ".json":
                temporary.write_bytes(_json(data))
            else:
                raise ValueError("Derived result extension must be .csv, .npz or .json")
            provenance["output"] = {"file": path.name, "sha256": _sha(temporary), "size_bytes": temporary.stat().st_size}
            # Exclusive destination creation prevents concurrent scripts from
            # replacing one another or an existing original file.
            created_path = created_sidecar = False
            try:
                with sidecar.open("xb") as stream:
                    created_sidecar = True
                    stream.write(_json(provenance))
                with path.open("xb") as destination:
                    created_path = True
                    with temporary.open("rb") as source:
                        for block in iter(lambda: source.read(1024 * 1024), b""):
                            destination.write(block)
            except BaseException:
                if created_path:
                    path.unlink(missing_ok=True)
                if created_sidecar:
                    sidecar.unlink(missing_ok=True)
                raise
        finally:
            temporary.unlink(missing_ok=True)
        return {"path": str(path), "provenance_path": str(sidecar), "sha256": provenance["output"]["sha256"]}
