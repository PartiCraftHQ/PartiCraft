"""Resume an official release download using byte ranges and verify its lock.

Only stdlib is needed. Every successful segment must match the requested range;
the assembled archive is accepted only after size and SHA256 verification.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen


def download(lock: dict, output: Path, connections: int = 16) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    size = int(lock['size_bytes'])
    expected_digest = str(lock['sha256']).lower()
    if output.is_file():
        with output.open('rb') as reader:
            actual_digest = hashlib.file_digest(reader, 'sha256').hexdigest()
        if output.stat().st_size == size and actual_digest == expected_digest:
            print(f'Already verified: {output.name}', flush=True)
            return output
        raise ValueError('Existing archive does not match its lock; inspect it before replacing it.')

    segment_directory = output.with_name(output.name + '.segments')
    segment_directory.mkdir(exist_ok=True)
    chunk_size = 4 * 1024 * 1024
    chunks = [(i, start, min(start + chunk_size, size) - 1)
              for i, start in enumerate(range(0, size, chunk_size))]

    def fetch(chunk: tuple[int, int, int]) -> Path:
        index, start, end = chunk
        target = segment_directory / f'{index:04d}.part'
        expected_size = end - start + 1
        if target.is_file() and target.stat().st_size == expected_size:
            return target
        temporary = target.with_suffix('.download')
        request = Request(lock['download_url'], headers={
            'Range': f'bytes={start}-{end}',
            'User-Agent': 'PartiCraft-runtime-bootstrap',
        })
        for attempt in range(3):
            try:
                with urlopen(request, timeout=60) as response:
                    expected_range = f'bytes {start}-{end}/{size}'
                    if response.status != 206 or response.headers.get('Content-Range') != expected_range:
                        raise ValueError(f'Official server did not honor byte range {start}-{end}')
                    with temporary.open('wb') as writer:
                        while data := response.read(1024 * 1024):
                            writer.write(data)
                if temporary.stat().st_size != expected_size:
                    raise ValueError(f'Incomplete runtime segment {index}')
                temporary.replace(target)
                return target
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)
        raise AssertionError('Unreachable')

    completed = 0
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=connections) as pool:
        pending = {pool.submit(fetch, chunk): chunk for chunk in chunks}
        for future in as_completed(pending):
            future.result()
            chunk = pending[future]
            completed += chunk[2] - chunk[1] + 1
            elapsed = max(time.monotonic() - started, 0.01)
            print(f'{completed / size:.0%} verified segments ({completed / 1024**2:.1f} MiB, {completed / elapsed / 1024**2:.2f} MiB/s)', flush=True)

    assembled = output.with_name(output.name + '.assembled')
    digest = hashlib.sha256()
    with assembled.open('wb') as writer:
        for index, _, _ in chunks:
            with (segment_directory / f'{index:04d}.part').open('rb') as reader:
                while data := reader.read(1024 * 1024):
                    writer.write(data)
                    digest.update(data)
    if assembled.stat().st_size != size or digest.hexdigest() != expected_digest:
        raise ValueError('Assembled runtime archive failed official size/SHA256 verification.')
    assembled.replace(output)
    print(f'Official SHA256 verified: {output.name}', flush=True)
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--connections', type=int, default=16, choices=range(1, 33))
    arguments = parser.parse_args()
    download(json.loads(arguments.lock.read_text(encoding='utf-8-sig')),
             arguments.output, arguments.connections)
