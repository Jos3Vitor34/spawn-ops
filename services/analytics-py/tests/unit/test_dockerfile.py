"""Guards the cold-start bytecode setup and the base image pins of the production images."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SERVICES = Path(__file__).resolve().parents[3]
DOCKERFILE = SERVICES / "analytics-py" / "Dockerfile"


def test_runtime_stage_precompiles_the_standard_library() -> None:
    """The official python image ships no stdlib .pyc files, and the runtime cannot write them.

    Without this step every Cloud Run cold start recompiles each stdlib module it imports.
    """
    runtime_stage = DOCKERFILE.read_text(encoding="utf-8").split(" AS runtime", maxsplit=1)[1]
    as_root, _, _ = runtime_stage.partition("\nUSER ")

    steps = [line for line in as_root.splitlines() if line.startswith("RUN python -m compileall ")]
    assert len(steps) == 1
    assert steps[0].endswith(" /usr/local/lib/python3.12")


@pytest.mark.parametrize("service", ["analytics-py", "collector-go"])
def test_external_images_are_pinned_by_digest(service: str) -> None:
    """A tag can be moved to another image; a digest cannot."""
    text = (SERVICES / service / "Dockerfile").read_text(encoding="utf-8")
    flags = re.MULTILINE | re.IGNORECASE
    stages = set(re.findall(r"^FROM .+ AS (\S+)$", text, flags))
    bases = re.findall(r"^FROM (?:--platform=\S+ )?(\S+)", text, flags)
    copied = re.findall(r"^COPY .*--from=(\S+)", text, flags)

    assert bases
    unpinned = [
        image
        for image in bases
        if image not in stages and not re.search(r"@sha256:[0-9a-f]{64}$", image)
    ]
    assert unpinned == []
    # Dependabot reads FROM lines only, so an image named in COPY --from would never be updated.
    assert [image for image in copied if image not in stages] == []
