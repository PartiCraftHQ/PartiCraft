"""Deprecated no-op: local whisper.cpp decoder and offline Whisper weights have been removed."""
from argparse import ArgumentParser
from pathlib import Path


def prepare(runtime: Path, source_models: Path | None = None, cache: Path | None = None) -> None:
    print('Offline Whisper decoder and weights have been removed; skipping local voice staging.')


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('runtime', type=Path)
    parser.add_argument('--source-models', type=Path, default=None)
    parser.add_argument('--cache', type=Path, default=None)
    args = parser.parse_args()
    prepare(args.runtime, args.source_models, args.cache)
