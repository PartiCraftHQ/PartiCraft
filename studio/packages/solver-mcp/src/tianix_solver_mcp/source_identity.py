"""Immutable exact native-I/O identity receipts; standard library only.

Reading a receipt never opens CAD, starts a process or rewrites its source.
The same module is staged into the independent native Python runtime.
"""
import hashlib
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile


SCHEMA = 'particraft-native-io-identity/v1'
PROTOCOL = 'plain-part-feature-savecopy-coldread/v1'
METHOD = 'native-brep-no-mesh-state-independent-sha256/v1'
_HASHES = {}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def local_path(value):
    path = os.path.abspath(os.fspath(value))
    if os.name == 'nt' and not path.startswith('\\\\?\\'):
        path = '\\\\?\\UNC\\' + path[2:] if path.startswith('\\\\') else '\\\\?\\' + path
    return Path(path)


def sha(path):
    path = local_path(path)
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    if key not in _HASHES:
        checksum = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                checksum.update(block)
        value = checksum.hexdigest()
        after = path.stat()
        if (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError('原生身份证明文件读取期间发生变化。')
        if len(_HASHES) > 256:
            _HASHES.clear()
        _HASHES[key] = value
    return _HASHES[key]


def descriptor(source):
    """Only complete existing saved/frozen bindings can gain an I/O variant."""
    binding = source.get('native_snapshot_binding')
    names = source.get('objects')
    live = source.get('geometry_identities')
    frozen = source.get('frozen_geometry_identities')
    basis = source.get('placement_basis', 'local')
    if (not isinstance(names, list) or not names or any(not isinstance(n, str) or not n for n in names)
            or len(set(names)) != len(names) or basis not in ('local', 'global')
            or not isinstance(live, dict) or not isinstance(frozen, dict)
            or set(live) != set(names) or set(frozen) != set(names)
            or not isinstance(binding, dict) or binding.get('schema') != 'particraft-native-snapshot-binding/v1'
            or binding.get('saved_current') is not True or binding.get('verified_frozen_identity') is not True
            or binding.get('document') != source.get('document') or binding.get('path') != source.get('path')
            or binding.get('objects') != sorted(names) or binding.get('geometry_identities') != live
            or binding.get('geometry_signature') != source.get('geometry_signature')
            or binding.get('document_sha256') != source.get('sha256')
            or binding.get('placement_basis', 'local') != basis
            or source.get('fingerprint_method', METHOD) != METHOD
            or not source.get('snapshot_path') or not source.get('sha256')):
        raise ValueError('来源缺少完整的已验证冻结身份，未派生新身份。')
    for group in (live, frozen):
        for item in group.values():
            if (not isinstance(item, dict) or not isinstance(item.get('shape_fingerprint'), str)
                    or not item['shape_fingerprint'] or 'placement' not in item):
                raise ValueError('来源身份组不完整，未逐对象拼接来源。')
    if (digest(live) != source.get('geometry_signature')
            or source.get('shape_fingerprints') != {name: frozen[name]['shape_fingerprint'] for name in names}):
        raise ValueError('来源完整组摘要与冻结指纹记录不一致。')
    # Include every source pose and the full original version binding. The
    # source snapshot location is explicit evidence, not a guessed file name.
    value = dict(schema=SCHEMA, protocol=PROTOCOL, fingerprint_method=METHOD,
                 source_snapshot_path=str(Path(source['snapshot_path']).resolve()), source_sha256=source['sha256'],
                 binding_sha256=digest(binding), objects=sorted(names), placement_basis=basis,
                 input_identities=frozen)
    digest(value)  # Reject non-finite/unsupported data before creating paths.
    return value


def proof_path(source):
    value = descriptor(source)
    return Path(value['source_snapshot_path']).parent / 'native-io-identity' / digest(value) / 'proof.json'


def load_proof(source):
    expected = descriptor(source)
    path = proof_path(source)
    value = json.loads(local_path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict) or any(value.get(k) != v for k, v in expected.items()):
        raise ValueError('原生I/O身份证明与完整冻结来源不一致。')
    runtime = value.get('runtime') or {}
    if (not isinstance(runtime.get('kernel_version'), list) or not runtime['kernel_version']
            or not all(isinstance(v, str) for v in runtime['kernel_version'])
            or not isinstance(runtime.get('occ_version'), str) or not runtime['occ_version']):
        raise ValueError('原生I/O身份证明缺少实际内核版本。')
    mapping = value.get('object_mapping')
    output = value.get('output_identities')
    if (not isinstance(mapping, dict) or set(mapping) != set(expected['objects'])
            or any(not isinstance(n, str) or not n for n in mapping.values())
            or len(set(mapping.values())) != len(mapping)
            or not isinstance(output, dict) or set(output) != set(expected['objects'])):
        raise ValueError('原生I/O身份证明缺少完整对象组。')
    for name, item in output.items():
        if (not isinstance(item, dict) or set(item) != {'shape_fingerprint', 'placement'}
                or not isinstance(item['shape_fingerprint'], str) or not item['shape_fingerprint']
                or item['placement'] != expected['input_identities'][name]['placement']):
            raise ValueError('原生I/O身份证明没有保留原始完整位姿。')
    target = Path(value.get('output_path') or '').resolve()
    if (not target.is_relative_to(path.parent.resolve()) or target.suffix.lower() != '.brep'
            or not value.get('output_sha256') or sha(target) != value['output_sha256']
            or sha(expected['source_snapshot_path']) != expected['source_sha256']):
        raise ValueError('原生I/O身份证明的不可变文件摘要不一致。')
    # The receipt cannot point to a restored user document with custom hooks.
    # Its exact file must contain only the recorded plain native Shape copies.
    with zipfile.ZipFile(local_path(target)) as archive:
        document = ET.fromstring(archive.read('Document.xml'))
        objects = document.findall('.//Objects/Object')
        if ({item.get('name') for item in objects} != set(mapping.values())
                or any(item.get('type') != 'Part::Feature' for item in objects)
                or document.findall('.//Property[@name="Proxy"]')):
            raise ValueError('原生I/O身份证明不是独立的普通Shape副本。')
    digest(output)
    return value


def read_proof(source):
    try:
        return load_proof(source)
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, ET.ParseError):
        return None


def groups(source):
    proof = read_proof(source)
    return [proof['output_identities']] if proof is not None else []
