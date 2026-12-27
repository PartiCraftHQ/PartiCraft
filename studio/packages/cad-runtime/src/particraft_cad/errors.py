class CadError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def check_cad_wait():
    """Cooperative checkpoints for one-shot CAD children, including pre-commit."""
    import os
    import time

    deadline = os.environ.get("PARTICRAFT_CAD_DEADLINE")
    lease = os.environ.get("PARTICRAFT_CAD_LEASE")
    if deadline and time.monotonic() >= float(deadline):
        raise CadError("cad_cancelled", "CAD deadline expired before publication.", {"reason": "deadline"})
    if lease and not os.path.isdir(lease):
        raise CadError("cad_cancelled", "CAD lease lost before publication.", {"reason": "lease_lost"})
