"""What names one track's evidence: its audio tree, the join curve and the files' stamps."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from podcast_mcp.engines.audio import Audio, tree_nodes
from podcast_mcp.util.fingerprint import FileStamp


@dataclass(frozen=True, eq=False)
class EvidenceKey:
    """Everything the evaluator reads: two equal keys evaluate to the same samples."""

    tree: Audio
    curve: str
    revisions: tuple[FileStamp, ...]

    @cached_property
    def nodes(self) -> tuple[object, ...]:
        return tree_nodes(self.tree)

    @cached_property
    def _hash(self) -> int:
        return hash((self.nodes, self.curve, self.revisions))

    def __hash__(self) -> int:
        return self._hash

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, EvidenceKey):
            return NotImplemented
        return (self.nodes, self.curve, self.revisions) == (
            other.nodes,
            other.curve,
            other.revisions,
        )
