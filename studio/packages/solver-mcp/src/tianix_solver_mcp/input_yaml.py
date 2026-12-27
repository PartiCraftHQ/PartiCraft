"""Decode native model YAML with a local scientific-number compatibility rule.

This supplements PyYAML's SafeLoader; it is not a complete YAML 1.2 loader.
Other existing scalar, anchor and safe-construction behavior is retained.
"""
from __future__ import annotations

import re

import yaml


class _NativeInputLoader(yaml.SafeLoader):
    pass


# SafeLoader's subclass API copies the resolver table before adding this rule.
# Only plain scientific numbers gain resolution; quoted/explicit strings do not.
_NativeInputLoader.add_implicit_resolver(
    'tag:yaml.org,2002:float',
    re.compile(r'^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[eE][+-]?[0-9]+$'),
    list('-+0123456789.'),
)


def load_native_yaml(stream):
    return yaml.load(stream, Loader=_NativeInputLoader)
