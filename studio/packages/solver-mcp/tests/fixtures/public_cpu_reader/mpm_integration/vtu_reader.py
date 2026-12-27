"""Public VTU point-data access. XML indexes metadata; VTK decodes numbers."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import math
import posixpath
import xml.etree.ElementTree as ET
from xml.parsers import expat

import numpy as np

from .common import IntegrationError, artifact_ref, digest, json_bytes

FORMAT = "mpm.native.vtu"
READER_REVISION = "vtk-9.5.2-vtu-points/1"
_TYPES = {"Float32": "float32", "Float64": "float64", "Int8": "int8", "UInt8": "uint8",
          "Int16": "int16", "UInt16": "uint16", "Int32": "int32", "UInt32": "uint32",
          "Int64": "int64", "UInt64": "uint64"}


def _stamp(path):
    s = Path(path).stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def _invalid(message):
    return IntegrationError("RESULT_VTU_INVALID", message, 409)


def point_metadata(path):
    """Read standard XML descriptors, including raw-appended headers, not numbers."""
    before = _stamp(path)
    stack, pieces, fields, cells = [], [], {}, {}
    points = None
    parser = expat.ParserCreate()

    class HeaderDone(Exception):
        pass

    def start(tag, attrs):
        nonlocal points
        if tag == "VTKFile" and attrs.get("type") != "UnstructuredGrid":
            raise _invalid("Only serial UnstructuredGrid VTU is supported.")
        if tag == "AppendedData":
            raise HeaderDone()
        if tag == "Piece":
            pieces.append((int(attrs["NumberOfPoints"]), int(attrs["NumberOfCells"])))
        if tag == "DataArray" and stack:
            association = stack[-1]
            if association in {"PointData", "CellData", "Points"}:
                dtype = _TYPES.get(attrs.get("type"))
                components = int(attrs.get("NumberOfComponents", "1"))
                if dtype is None or components < 1:
                    raise _invalid("Unsupported VTU numeric type or component count.")
                spec = {"data_type": dtype, "components": components, "encoding": attrs.get("format", "ascii")}
                if all("ComponentName" + str(i) in attrs for i in range(components)):
                    spec["component_names"] = [attrs["ComponentName" + str(i)] for i in range(components)]
                if spec["encoding"] not in {"ascii", "binary", "appended"}:
                    raise _invalid("Unsupported VTU DataArray encoding.")
                if association == "Points":
                    points = spec
                else:
                    target = fields if association == "PointData" else cells
                    name = attrs.get("Name")
                    if not name or name in target:
                        raise _invalid("VTU arrays require unique names within their association.")
                    target[name] = spec
        stack.append(tag)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: stack.pop()
    parser.StartDoctypeDeclHandler = lambda *args: (_ for _ in ()).throw(_invalid("DTD is unsupported in VTU metadata."))
    try:
        with Path(path).open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                parser.Parse(block, False)
            parser.Parse(b"", True)
    except HeaderDone:
        pass
    except (expat.ExpatError, ValueError, KeyError) as error:
        raise _invalid("Incomplete or invalid VTU XML metadata.") from error
    if _stamp(path) != before:
        raise _invalid("VTU changed while reading metadata.")
    if len(pieces) != 1 or points is None or points["components"] != 3 or min(pieces[0]) < 0:
        raise _invalid("VTU requires one Piece and a three-component Points array.")
    return {"count": pieces[0][0], "cell_count": pieces[0][1], "points": points,
            "point_arrays": fields, "cell_arrays": cells}


def read_points(path):
    """Decode only through the mature CPU reader; preserve native point arrays."""
    before = _stamp(path)
    header = point_metadata(path)
    try:
        from vtkmodules.vtkIOXML import vtkXMLUnstructuredGridReader
        from vtkmodules.util.numpy_support import vtk_to_numpy
        from vtkmodules.vtkCommonCore import vtkVersion
    except ImportError as error:
        raise IntegrationError("RESULT_READER_UNAVAILABLE", "Pinned VTK reader dependency is not supplied.", 503) from error
    if vtkVersion.GetVTKVersion() != "9.5.2":
        raise IntegrationError("RESULT_READER_UNAVAILABLE", "VTK reader version differs from the declared dependency.", 503)
    reader = vtkXMLUnstructuredGridReader()
    errors = []
    reader.AddObserver("ErrorEvent", lambda obj, event: errors.append(event))
    reader.SetFileName(str(path))  # Content-addressed assets need no filename suffix.
    reader.Update()
    output = reader.GetOutput()
    if errors or reader.GetErrorCode() or output.GetNumberOfPoints() != header["count"] or output.GetNumberOfCells() != header["cell_count"]:
        raise _invalid("VTK could not read the declared complete point/cell counts.")
    if output.GetPoints() is None:
        raise _invalid("VTU has no Points array.")
    positions = vtk_to_numpy(output.GetPoints().GetData()).copy()
    arrays = {}
    for name, spec in header["point_arrays"].items():
        native = output.GetPointData().GetArray(name)
        if native is None:
            raise _invalid("A declared PointData array could not be read: " + name)
        value = vtk_to_numpy(native).copy()
        shape = (header["count"],) if spec["components"] == 1 else (header["count"], spec["components"])
        if value.shape != shape or str(value.dtype) != spec["data_type"]:
            raise _invalid("VTU PointData shape/type mismatch: " + name)
        arrays[name] = value
    if positions.shape != (header["count"], 3) or not all(np.isfinite(a).all() for a in [positions, *arrays.values()]):
        raise _invalid("VTU points/fields contain nonfinite or inconsistent values.")
    if _stamp(path) != before:
        raise _invalid("VTU changed while reading numeric arrays.")
    return positions, arrays


def index_pvd(artifacts, read_path, read_bytes, parameters):
    """Resolve only actual owned PVD references and explicit time/phase facts."""
    by_name = {}
    for artifact in artifacts:
        by_name.setdefault(artifact.get("display_name"), []).append(artifact)
    enabled = [label for key, label in (("particles", "solid"), ("water", "water"))
               if parameters.get(key, {}).get("enabled") is True]
    found, seen = [], set()
    for pvd in artifacts:
        name = pvd.get("display_name", "")
        if PurePosixPath(name).suffix.lower() != ".pvd":
            continue
        try:
            doc = ET.fromstring(read_bytes(pvd["artifact_id"]))
            if doc.tag != "VTKFile" or doc.get("type") != "Collection":
                raise _invalid("PVD must be a standard VTK Collection.")
            for entry in doc.findall("./Collection/DataSet"):
                time = float(entry.attrib["timestep"])
                if not math.isfinite(time):
                    raise _invalid("PVD time must be finite.")
                relative = entry.attrib["file"]
                if "\\" in relative or ":" in relative or PurePosixPath(relative).is_absolute():
                    raise _invalid("PVD file reference must be a relative owned artifact.")
                target = posixpath.normpath(posixpath.join(str(PurePosixPath(name).parent), relative))
                matches = by_name.get(target, [])
                if target.startswith("../") or len(matches) != 1 or PurePosixPath(target).suffix.lower() != ".vtu":
                    raise _invalid("PVD reference is missing, ambiguous or unsupported.")
                if entry.get("part", "0") != "0":
                    raise _invalid("Multipart PVD samples are not supported by this representation.")
                group = entry.get("group", "")
                phase = group if group in {"solid", "water"} else enabled[0] if len(enabled) == 1 else "points"
                if group in {"solid", "water"} and group not in enabled:
                    raise _invalid("PVD phase conflicts with immutable effective parameters.")
                artifact = matches[0]
                identity = (phase, time, artifact["artifact_id"])
                if identity in seen:
                    continue
                if any(x["phase"] == phase and x["time"] == time for x in found):
                    raise _invalid("Multiple VTUs for one phase/time require multipart semantics.")
                seen.add(identity)
                metadata = point_metadata(read_path(artifact["artifact_id"]))
                found.append({"phase": phase, "time": time, "artifact": artifact, "pvd": pvd, "metadata": metadata})
        except (ET.ParseError, ValueError, KeyError) as error:
            raise _invalid("Incomplete or invalid PVD metadata.") from error
    return sorted(found, key=lambda item: (item["phase"], item["time"]))


def append_datasets(manifest, parameters, read_path, read_bytes, register, get_artifact, field, sample_index, representation):
    """Return new datasets only; existing NPZ datasets/identities are untouched."""
    existing = {d["id"] for d in manifest["datasets"]}
    enabled = {label for key, label in (("particles", "solid"), ("water", "water"))
               if parameters.get(key, {}).get("enabled") is True}
    if enabled and enabled.issubset(existing):
        return False
    grouped = {}
    for item in index_pvd(manifest["artifacts"], read_path, read_bytes, parameters):
        label = item["phase"]
        if label not in existing:
            grouped.setdefault(label, []).append(item)
    for label, items in grouped.items():
        union, samples = {}, []
        native_names = {name for item in items for name in item["metadata"]["point_arrays"]}
        # Reserve all ordinary native IDs before allocating any collision alias.
        # This keeps existing IDs stable even if a raw Name equals an alias.
        used = {label + ".position"}
        ids = {}
        for native in sorted(native_names):
            preferred = label + "." + native
            if preferred not in used:
                ids[native] = preferred
                used.add(preferred)
        for native in sorted(native_names.difference(ids)):
            base = label + ".point_data." + native
            chosen, suffix = base, 2
            while chosen in used:
                chosen = base + "." + str(suffix)
                suffix += 1
            ids[native] = chosen
            used.add(chosen)
        for item in items:
            header, artifact = item["metadata"], item["artifact"]
            specs = [("Points", "position", header["points"]),
                     *(("PointData", key, spec) for key, spec in header["point_arrays"].items())]
            names = []
            for association, key, spec in specs:
                shape = () if spec["components"] == 1 else (spec["components"],)
                name = label + ".position" if association == "Points" else ids[key]
                source_key = "Points" if association == "Points" else key
                descriptor = field(name, np.empty((0, *shape), dtype=spec["data_type"]), label, source_key)
                descriptor["association"]["kind"] = "point"
                if "component_names" in spec:
                    descriptor["components"] = spec["component_names"]
                descriptor["semantics"].update(source_association=association,
                    entity_identity="saved VTU point row; particle_id, when present, remains a separate original array")
                if association == "PointData" and name != label + "." + key:
                    descriptor["unit"] = "native:unspecified"
                # Generic point sets have no established MPM field/unit/phase semantics.
                if label == "points":
                    descriptor["unit"] = "native:unspecified"
                    descriptor["semantics"] = {"source_key": source_key,
                        "source_association": association,
                        "entity_identity": "sample-local VTU point row; unknown material phase"}
                if name in union and any(union[name][key] != descriptor[key]
                                         for key in ("data_type", "shape", "components", "unit")):
                    raise _invalid("Point field schema changes between samples: " + name)
                union[name] = descriptor
                names.append(name)
            topology = digest(json_bytes({"asset_sha256": artifact["sha256"], "association": "point", "count": header["count"]}))
            samples.append({"id": "vtu-" + digest(json_bytes([artifact_ref(item["pvd"]), artifact_ref(artifact), item["time"], label]))[:24],
                "coordinates": {"time": item["time"]}, "topology_revision": topology, "field_ids": names,
                "representations": [representation(FORMAT, artifact, names, "Unmodified original VTU PointData and Points",
                    phase=None if label == "points" else label, entity_count=header["count"], source_pvd=artifact_ref(item["pvd"]),
                    source_time="PVD DataSet timestep", cell_arrays=header["cell_arrays"], reader=READER_REVISION)]})
        index = sample_index(samples, register, label + "-vtu")
        if "artifact" in index:
            manifest["artifacts"].append(get_artifact(index["artifact"]["artifact_id"]))
        manifest["datasets"].append({"id": label, "label": label + " VTU points",
            "axes": [{"id": "time", "label": "Time", "kind": "time", "unit": "s"}],
            "fields": list(union.values()), "sample_index": index})
    return bool(grouped)


def field_arrays(path, fields):
    positions, native = read_points(path)
    arrays = {}
    for spec in fields:
        key = spec["semantics"]["source_key"]
        arrays[spec["id"]] = positions if spec["semantics"]["source_association"] == "Points" else native[key]
    return positions, arrays
