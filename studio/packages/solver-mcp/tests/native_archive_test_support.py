"""Build the legacy native ZIP encoding independently of product ZIP writers."""
import io
import struct
import zipfile


def legacy_native_archive(path, entries, *, comment=b''):
    """Patch same-length ASCII header names to native UTF-8 bytes, flag unset."""
    stream = io.BytesIO()
    originals = []
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.comment = comment
        for index, (name, payload) in enumerate(entries):
            raw = name.encode('utf-8')
            placeholder = (str(index) + 'x' * len(raw))[:len(raw)]
            info = zipfile.ZipInfo(placeholder)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.comment = b'entry metadata'
            info.external_attr = 0o100644 << 16
            archive.writestr(info, payload)
            originals.append(raw)
    data = bytearray(stream.getvalue())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        central = archive.start_dir
        for entry, raw in zip(archive.infolist(), originals):
            local = entry.header_offset
            assert data[local:local+4] == b'PK\x03\x04'
            assert data[central:central+4] == b'PK\x01\x02'
            assert struct.unpack_from('<H', data, local+26)[0] == len(raw)
            data[local+30:local+30+len(raw)] = raw
            data[central+46:central+46+len(raw)] = raw
            central += 46 + sum(struct.unpack_from('<H', data, central+offset)[0] for offset in (28,30,32))
    path.write_bytes(data)


def native_header_names(path):
    result = []
    data = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for entry in archive.infolist():
            local = entry.header_offset
            size = struct.unpack_from('<H', data, local+26)[0]
            result.append((data[local+30:local+30+size], entry.flag_bits & 0x800))
    return result
