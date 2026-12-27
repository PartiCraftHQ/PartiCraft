from types import SimpleNamespace

import pytest

from tianix_compute.protocol_gateway import ProtocolGateway


@pytest.mark.parametrize('phase,keys,expected', [
    ('solid', ['stress', 'mass', 'volume', 'stress_mean'], ['stress']),
    ('water', ['mass', 'pressure', 'volume'], ['pressure']),
    ('rigid_surface', ['velocity', 'contact_normal_force', 'displacement'], ['velocity', 'displacement']),
])
def test_preview_only_requests_default_or_explicit_fields(phase, keys, expected):
    class RequestCaptured(Exception):
        pass

    def preview(job, payload):
        raise RequestCaptured(payload['field_ids'])

    fields = [dict(id=k, label=k, association=dict(kind='point', spatial=True), unit='1', shape=[]) for k in keys]
    dataset = dict(id=phase, fields=fields)
    manifest = dict(solver=dict(id='mpm.unified.implicit'), datasets=[dataset])
    client = SimpleNamespace(protocol=lambda: dict(limits={}), preview=preview)
    gateway = object.__new__(ProtocolGateway)
    gateway.legacy = SimpleNamespace(has=lambda _: False)
    gateway.manifest = lambda *args, **kwargs: (client, manifest)
    gateway.samples = lambda *_: [dict(id='frame', coordinates=dict(time=0), field_ids=keys)]
    for key in [None, 'position', *keys]:
        with pytest.raises(RequestCaptured) as caught:
            gateway.frame('job', 0, field=key)
        assert caught.value.args[0] == (expected if key is None else [] if key == 'position' else [key])
