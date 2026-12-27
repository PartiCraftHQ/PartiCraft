"""Versioned plugin contracts; no Studio, Agent or numerical implementation."""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Callable

PROTOCOL_VERSION = 'tianix-adapter/v1'

@dataclass(frozen=True)
class Installation:
    id: str
    adapter: str
    executable: str
    version: str
    label: str

class SolverAdapter(Protocol):
    id: str
    label: str
    capabilities: dict
    def discover(self, paths: list[str]) -> list[Installation]: ...
    def prepare(self, model: dict, directory: Path) -> dict: ...
    def execute(self, installation: Installation, directory: Path, run: Callable, progress: Callable) -> dict: ...

