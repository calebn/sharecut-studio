"""A short show that is edited while an older view of it is still on screen."""

from __future__ import annotations

from typing import Any

from actors import HOST_PERSON
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService


class Show:
    """Host: d 0-30, c 60-65, e 100-105. Guest: g 0-30. Music: m 115-145."""

    def __init__(self, root) -> None:
        self._sent = 0
        with write_grant(WriteGrantKind.DISPATCHER):
            ws = ProjectWorkspace.open(root)
            ws.project.timeline.tracks = [
                Track(
                    id=name,
                    label=name,
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path=f"raw/{name}.wav", duration_sec=400.0),
                )
                for name in ("host", "guest")
            ]
            ws.project.timeline.clips = [
                Clip(
                    id=name,
                    track_id=track,
                    source_start=start,
                    source_end=start + long,
                    timeline_start=start,
                )
                for name, track, start, long in (
                    ("d", "host", 0.0, 30.0),
                    ("c", "host", 60.0, 5.0),
                    ("e", "host", 100.0, 5.0),
                    ("g", "guest", 0.0, 30.0),
                )
            ]
            music = MediaAsset(path="raw/music.wav", duration_sec=400.0)
            ws.project.timeline.tracks.append(
                Track(id="music", label="music", role=TrackRole.MUSIC, media=music)
            )
            ws.project.timeline.clips.append(
                Clip(id="m", track_id="music", source_start=0, source_end=30, timeline_start=115)
            )
            ws.save()
        self.sync = DocumentSyncService(ws)
        self.send("SetTrackFader", {"track_id": "guest", "fader_db": -1.0})
        self.seen = self.sync.ws.project.history.head_id()

    def send(self, kind: str, payload: dict[str, Any]) -> Any:
        self._sent += 1
        reply = self.sync.submit(
            DocumentCommand(
                type=kind,
                payload=payload,
                client_id="one-window",
                client_seq=self._sent,
                role="viewer",
            ),
            actor=HOST_PERSON,
        )
        assert reply["ok"], reply
        return reply

    def cut(self, start: float, end: float) -> None:
        self.send(
            "CutRange",
            {
                "start": start,
                "end": end,
                "mode": "ripple",
                "track_ids": ["host", "guest"],
                "use_inaudible_opt": False,
                "override_audio_checks": True,
            },
        )

    def start(self, name: str) -> float:
        return next(c.timeline_start for c in self.sync.ws.project.clips if c.id == name)
