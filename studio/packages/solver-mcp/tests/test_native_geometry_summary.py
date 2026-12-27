from copy import deepcopy
import math
from types import SimpleNamespace as NS

from tianix_solver_mcp import native_geometry_summary as summary
from tianix_solver_mcp import native_geometry


def shape(surface_names=('Cylinder', 'Plane'), radius=250):
    surfaces = [type(name, (), {'Radius': radius})() for name in surface_names]
    return NS(ShapeType='Solid', Solids=[1], Faces=[NS(Surface=value) for value in surfaces],
              Edges=[1], Volume=123., isNull=lambda: False, isValid=lambda: True,
              isClosed=lambda: True, optimalBoundingBox=lambda _:
              NS(XMin=0., YMin=0., ZMin=400., XMax=250., YMax=250., ZMax=8400.,
                 XLength=250., YLength=250., ZLength=8000.))


def measured(shape):
    namespace = {}
    exec(summary.NATIVE_SOURCE, namespace)
    return namespace['measured_document_summary'](NS(Name='ActualDoc', Objects=[
        NS(Name='ActualBody', Label='misleading square r=150', TypeId='Part::Feature', Shape=shape)]))


def test_native_getters_distinguish_shape_extents_surface_types_and_radii():
    result = measured(shape(('Cylinder', 'Cone', 'Plane')))
    item = result['objects'][0]
    assert item['shape_type'] == 'Solid'
    assert item['dimensions_mm'] == [250., 250., 8000.]
    assert item['bbox_min_mm'] == [0., 0., 400.]
    assert item['volume_mm3'] == 123.
    cylinder, cone, plane = item['surfaces']
    assert cylinder['Radius_mm'] == [250.]
    assert cylinder['face_samples'] == ['Face1']
    assert 'Radius_mm' not in cone and 'Radius_mm' not in plane
    assert not any(surface['type'] == 'Sphere' for surface in item['surfaces'])


def test_actual_sphere_and_compound_solids_are_measured_separately():
    sphere = shape(('Sphere',), radius=75.)
    compound = shape()
    compound.ShapeType = 'Compound'
    compound.Solids = [sphere, shape()]
    solids = measured(compound)['objects'][0]['solid_measurements']
    assert solids[0]['surfaces'][0]['Radius_mm'] == [75.]
    assert solids[1]['surfaces'][0]['Radius_mm'] == [250.]


def test_failed_native_measurement_remains_unknown():
    broken = shape()
    broken.isValid = lambda: (_ for _ in ()).throw(RuntimeError('invalid native getter'))
    item = measured(broken)['objects'][0]
    assert item['measurement_state'] == 'unavailable'
    assert 'invalid native getter' in item['measurement_error']
    assert 'shape_type' not in item


def test_import_summary_is_bounded_immutable_and_full_remains_available():
    measurements = measured(shape())
    measurements['objects'] *= 30
    measurements['object_count'] = 30
    original = dict(task={'operation_result': {'kind': 'import', 'geometry_measurements': measurements}})
    before = deepcopy(original)
    projected = native_geometry.agent_result(original)
    compact = projected['task']['operation_result']['geometry_measurements']
    assert compact['objects_omitted'] == 22
    assert len(compact['objects']) == 8
    assert original == before
    assert native_geometry.agent_result(original, 'full') is original


def test_current_published_summary_never_reuses_import_radii_after_an_edit():
    original = dict(document={'revision': 7, 'documents': [{'name': 'NewDoc', 'units': 'mm',
        'features': [{'name': 'EditedBody', 'visible': False, 'faces': 6, 'volume': 42.,
                      'dimensions': [1, 2, 3], 'shape_fingerprint': 'new-shape'}]}]},
        task={'operation_result': {'kind': 'import', 'geometry_measurements': measured(shape())}})
    result = native_geometry.agent_result(original)
    current = result['geometry_measurements']
    assert current['revision'] == 7
    assert current['objects'][0]['dimensions'] == [1, 2, 3]
    assert current['objects'][0]['visible'] is False
    assert 'not_measured' in current['analytic_surfaces']
    assert 'Radius' not in str(current)


def test_sampled_meridian_radius_is_separate_from_analytic_shaft_and_survives_rotation_translation():
    namespace = {}
    exec(summary.NATIVE_SOURCE, namespace)
    for axis, radial in [((0, 0, 1), (1, 0, 0)), ((1, 0, 0), (0, 1, 0))]:
        origin = (1234., -756., 9000.)
        cylinder = type('Cylinder', (), dict(Center=NS(**dict(zip('xyz', origin))),
            Axis=NS(**dict(zip('xyz', axis))), Radius=80.))()
        points = []
        for index in range(7):
            angle = index * math.pi / 12
            t, r = 300. - 25. * math.cos(angle), 25. * math.sin(angle)
            position = [origin[k] + t * axis[k] + r * radial[k] for k in range(3)]
            points.append(NS(Point=NS(**dict(zip('xyz', position)))))
        native = NS(Faces=[NS(Surface=cylinder)], Solids=[1], Vertexes=points)
        fits = namespace['measured_meridian_circle_fits'](native)
        assert len(fits) == 1
        fit = fits[0]
        assert math.isclose(fit['radius_mm'], 25., abs_tol=1.e-8)
        assert math.isclose(fit['center_axial_mm'], 300., abs_tol=1.e-8)
        assert abs(fit['center_radial_mm']) < 1.e-8
        assert fit['sample_count'] == 7
        assert fit['max_vertex_residual_mm'] < 1.e-8
        assert 'not an analytic surface' in fit['method']


def test_straight_meridian_vertices_do_not_invent_a_curvature_radius():
    namespace = {}
    exec(summary.NATIVE_SOURCE, namespace)
    cylinder = type('Cylinder', (), dict(Center=NS(x=0., y=0., z=0.),
        Axis=NS(x=0., y=0., z=1.), Radius=10.))()
    native = NS(Faces=[NS(Surface=cylinder)], Solids=[1],
        Vertexes=[NS(Point=NS(x=float(i), y=0., z=float(i))) for i in range(6)])
    assert namespace['measured_meridian_circle_fits'](native) == []
