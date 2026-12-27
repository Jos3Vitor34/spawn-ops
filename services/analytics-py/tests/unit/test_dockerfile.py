"""Guards the cold-start bytecode setup of the production image."""

from __future__ import annotations

from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"


def test_runtime_stage_precompiles_the_standard_library() -> None:
    """The official python image ships no stdlib .pyc files, and the runtime cannot write them.

    Without this step every Cloud Run cold start recompiles each stdlib module it imports.
    """
    runtime_stage = DOCKERFILE.read_text(encoding="utf-8").split(" AS runtime", maxsplit=1)[1]
    as_root, _, _ = runtime_stage.partition("\nUSER ")

    steps = [line for line in as_root.splitlines() if line.startswith("RUN python -m compileall ")]
    assert len(steps) == 1
    assert steps[0].endswith(" /usr/local/lib/python3.12")
