"""Read native BRep facts without classifying a model from labels or bounds."""

NATIVE_SOURCE = r'''
import math as _geometry_math


def measured_meridian_circle_fits(shape):
    # Faceted/conical approximations have no analytic Sphere.Radius. Describe
    # circular runs in their measured meridian vertices separately, with a
    # residual and sample range; this does not reclassify their BRep surfaces.
    cylinders = [face.Surface for face in shape.Faces
                 if type(face.Surface).__name__ == 'Cylinder']
    if not cylinders or len(shape.Solids) > 1:
        return []
    surface = cylinders[0]
    origin = [surface.Center.x, surface.Center.y, surface.Center.z]
    axis = [surface.Axis.x, surface.Axis.y, surface.Axis.z]
    magnitude = sum(value * value for value in axis) ** .5
    axis = [value / magnitude for value in axis]
    points = []
    for vertex in shape.Vertexes:
        delta = [getattr(vertex.Point, key) - origin[index] for index, key in enumerate(('x', 'y', 'z'))]
        axial = sum(value * axis[index] for index, value in enumerate(delta))
        radial = sum((value - axial * axis[index]) ** 2 for index, value in enumerate(delta)) ** .5
        points.append((axial, radial))
    points.sort()
    scale = max((abs(value) for point in points for value in point), default=1.)
    tolerance = max(1.e-7, scale * 1.e-9)
    unique = []
    for point in points:
        if not unique or _geometry_math.dist(point, unique[-1]) > tolerance:
            unique.append(point)
    fits, start = [], 0
    while start + 3 < len(unique) and len(fits) < 4:
        a, b, c = unique[start:start + 3]
        # Translate before fitting to avoid cancellation for faraway objects.
        bx, by = b[0] - a[0], b[1] - a[1]
        cx, cy = c[0] - a[0], c[1] - a[1]
        determinant = 2 * (bx * cy - by * cx)
        if abs(determinant) <= 1.e-10 * max(bx * bx + by * by, cx * cx + cy * cy, 1.e-20):
            start += 1
            continue
        b2, c2 = bx * bx + by * by, cx * cx + cy * cy
        center = (a[0] + (b2 * cy - c2 * by) / determinant,
                  a[1] + (bx * c2 - cx * b2) / determinant)
        radius = _geometry_math.dist(a, center)
        end = start + 3
        while end < len(unique) and abs(_geometry_math.dist(unique[end], center) - radius) <= tolerance:
            end += 1
        if end - start >= 4:
            samples = unique[start:end]
            fits.append(dict(method='circle through native meridian vertices; not an analytic surface',
                radius_mm=radius, axis_origin_mm=origin, axis_direction=axis,
                center_axial_mm=center[0], center_radial_mm=center[1],
                axial_range_mm=[samples[0][0], samples[-1][0]],
                radial_range_mm=[min(p[1] for p in samples), max(p[1] for p in samples)],
                sample_count=len(samples), sample_axial_radius_mm=[samples[0], samples[len(samples)//2], samples[-1]],
                max_vertex_residual_mm=max(abs(_geometry_math.dist(p, center) - radius) for p in samples),
                tolerance_mm=tolerance,
                limitation='Vertex fit only; between-vertex BRep geometry retains its reported surface types.'))
            start = end - 1
        else:
            start += 1
    return fits


def measured_shape_summary(shape):
    box = shape.optimalBoundingBox(False)
    groups = {}
    for index, face in enumerate(shape.Faces, 1):
        surface = face.Surface
        kind = type(surface).__name__
        group = groups.setdefault(kind, dict(type=kind, face_count=0, face_samples=[]))
        group['face_count'] += 1
        if len(group['face_samples']) < 6:
            group['face_samples'].append('Face' + str(index))
        # Cone.Radius is a reference-circle radius, not a spherical tip radius.
        if kind in ('Cylinder', 'Sphere', 'Toroid'):
            for attribute in ('Radius', 'MajorRadius', 'MinorRadius'):
                if hasattr(surface, attribute):
                    radii = group.setdefault(attribute + '_mm', [])
                    value = float(getattr(surface, attribute))
                    if value not in radii:
                        radii.append(value)
    for group in groups.values():
        for key, values in list(group.items()):
            if key.endswith('_mm'):
                values.sort()
                group[key + '_distinct_count'] = len(values)
                group[key + '_range'] = [values[0], values[-1]]
                group[key] = values[:6]
    result = dict(shape_type=shape.ShapeType, solids=len(shape.Solids),
                faces=len(shape.Faces), edges=len(shape.Edges),
                valid=shape.isValid(), closed=shape.isClosed(),
                volume_mm3=float(shape.Volume),
                bbox_min_mm=[box.XMin, box.YMin, box.ZMin],
                bbox_max_mm=[box.XMax, box.YMax, box.ZMax],
                dimensions_mm=[box.XLength, box.YLength, box.ZLength],
                surfaces=list(groups.values()),
                bounds_method='native-brep-optimal-no-triangulation')
    try:
        fits = measured_meridian_circle_fits(shape)
        if fits:
            result['meridian_vertex_circle_fits'] = fits
    except Exception as error:
        result['meridian_vertex_fit_unavailable'] = str(error)
    return result


def measured_document_summary(doc):
    objects = []
    for obj in doc.Objects:
        shape = getattr(obj, 'Shape', None)
        if shape is None or shape.isNull():
            continue
        item = dict(object=obj.Name, label=obj.Label, native_type=obj.TypeId)
        # Containers aggregate the children; keep their identity without
        # counting or deeply inspecting duplicate physical geometry.
        if obj.TypeId == 'App::Part':
            item['measurement_state'] = 'assembly-container-not-measured'
        else:
            try:
                item.update(measured_shape_summary(shape), measurement_state='measured')
                if len(shape.Solids) > 1:
                    item['solid_measurements'] = [dict(solid_index=index, **measured_shape_summary(solid))
                                                  for index, solid in enumerate(shape.Solids, 1)]
            except Exception as error:
                item.update(measurement_state='unavailable', measurement_error=str(error))
        objects.append(item)
    return dict(schema='particraft.native-geometry-measurements.v1',
                source='native BRep getters at import', units='mm; mm^3',
                document=doc.Name, objects=objects, object_count=len(objects),
                note='Bounds are extents, not a shape classification. Surface radii belong to the listed surface type and faces; labels are not measurements.')
'''


def compact_measurements(summary: dict, limit: int = 8) -> dict:
    """Keep default replies bounded; complete measurements stay in the receipt."""
    result = dict(summary)
    objects = summary.get('objects') or []
    compact = []
    for item in objects[:limit]:
        value = dict(item)
        surfaces = value.get('surfaces') or []
        if len(surfaces) > 8:
            value.update(surfaces=surfaces[:8], surface_types_omitted=len(surfaces) - 8)
        solids = value.get('solid_measurements')
        if isinstance(solids, list):
            value['solid_measurements'] = solids[:2]
            value['solids_omitted'] = max(0, len(solids) - 2)
        compact.append(value)
    result.update(objects=compact, objects_omitted=max(0, len(objects) - limit))
    return result


def published_measurements(document: dict) -> dict:
    """Expose existing publication facts; never manufacture analytic surfaces."""
    if (document.get('publication_state') == 'synchronizing'
            or any(doc.get('inspection_pending') is True for doc in document.get('documents') or [])):
        return dict(revision=document.get('revision'), source='published native measurements',
                    complete=False, objects=[], object_count=None, objects_omitted=None,
                    note='文件与视图同步中，当前对象测量尚未发布；数量未知，不能断言为空或未保存。')
    fields = ('name', 'label', 'type', 'visible', 'measurement_state', 'geometry_role',
              'faces', 'edges', 'solids', 'volume', 'dimensions', 'bbox_min', 'bbox_max',
              'bounds_method', 'valid', 'shape_fingerprint')
    objects = [dict(document=doc.get('name'), units=doc.get('units'),
                    **{key: feature[key] for key in fields if key in feature})
               for doc in document.get('documents') or []
               for feature in doc.get('features') or []
               if isinstance(feature, dict) and any(key in feature for key in ('faces', 'solids', 'dimensions'))]
    return dict(revision=document.get('revision'), source='published native measurements',
                objects=objects[:4], object_count=len(objects), objects_omitted=max(0, len(objects) - 4),
                analytic_surfaces='not_measured_in_publication; read import operation geometry_measurements or inspect native Face.Surface',
                note='Current revision only; import facts belong to their saved artifact. Bounds/labels do not classify shapes.')
