"""A record room's live media through a media server (SFU), run by the host (#6557).

With a media server configured, every person's live audio and video goes through it. The host
holds the server's secret and makes each call for each person over the record socket: a
``Live`` command publishes a person's tracks with their browser's offer, pulls other people's
tracks, sends the browser's answer, switches a camera's layer or closes tracks. Nobody ever
sees a media server session id or credential. With no media server the room stays
browser-to-browser (``Signal``) and a ``Live`` command is refused.

What each person publishes is kept here, in memory: a host restart loses the media server
sessions anyway, and every browser publishes and pulls again when the room reopens.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from typing import Annotated, Literal, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from podcast_mcp.config.runtime import (
    live_media_settings,
    reset_live_media_settings_for_tests,
)
from podcast_mcp.services.record.commands import RecordAuthzError
from podcast_mcp.services.record.live_media_results import (
    LiveEcho,
    LiveOp,
    LiveTracksEvent,
    LiveTrackWire,
)
from podcast_mcp.services.record.reducer import RecordStateError
from podcast_mcp.services.record.sfu_cloudflare import (
    MAX_TRACKS_PER_REQUEST,
    REFUSED_CODE,
    CloudflareSfu,
    LocalTrack,
    RemoteTrack,
    TracksResult,
)
from podcast_mcp.services.record.state import RecordRole
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.ws_limits import (
    RECORD_LIVE_MAX_PUBLISHED_TRACKS,
    RECORD_LIVE_MAX_PULLED_TRACKS,
    RECORD_LIVE_SDP_MAX_CHARS,
)

log = logging.getLogger(__name__)

LIVE_COMMAND = "Live"
OFF_CODE = "live_media_off"
GONE_CODE = "live_track_gone"
# Kept in `util/ws_limits.py`, which sizes a Live frame's description from them.
MAX_PUBLISHED_TRACKS = RECORD_LIVE_MAX_PUBLISHED_TRACKS
MAX_PULLED_TRACKS = RECORD_LIVE_MAX_PULLED_TRACKS
_NAME = r"^[a-z0-9]{1,24}$"
_MID = r"^[A-Za-z0-9_-]{1,32}$"
_RID = r"^[A-Za-z0-9_-]{1,16}$"
_PARTICIPANT = r"^[A-Za-z0-9_]{1,64}$"
_REQUEST_ID = r"^[A-Za-z0-9_-]{1,32}$"
_OPS: dict[str, LiveOp] = {op: op for op in ("publish", "pull", "answer", "layer", "close", "list")}
_Sdp = Annotated[str, Field(min_length=1, max_length=RECORD_LIVE_SDP_MAX_CHARS)]
_Mid = Annotated[str, Field(pattern=_MID)]


class LiveMediaProvider(Protocol):
    """The media server calls the host makes (``CloudflareSfu`` is the one provider)."""

    def new_session(self) -> str: ...

    def push_tracks(
        self, session_id: str, offer_sdp: str, tracks: Sequence[LocalTrack]
    ) -> TracksResult: ...

    def pull_tracks(
        self,
        session_id: str,
        tracks: Sequence[RemoteTrack],
        *,
        preferred_rid: str | None = None,
    ) -> TracksResult: ...

    def renegotiate(self, session_id: str, answer_sdp: str) -> None: ...

    def set_layer(self, session_id: str, mid: str, rid: str) -> None: ...

    def close_tracks(self, session_id: str, mids: Sequence[str]) -> None: ...


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Op(_Strict):
    # Echoed in the reply, so a browser with several requests in flight can match them.
    request_id: Annotated[str, Field(pattern=_REQUEST_ID)] | None = None
    # One media connection in the browser: a monitor restarted on the same socket sends a
    # new one, so its first publish or pull takes over like a new socket would.
    peer: Annotated[str, Field(pattern=_REQUEST_ID)] | None = None


class _PublishTrack(_Strict):
    mid: _Mid
    name: Annotated[str, Field(pattern=_NAME)]


class _Publish(_Op):
    op: Literal["publish"]
    offer: _Sdp
    tracks: list[_PublishTrack] = Field(min_length=1, max_length=MAX_PUBLISHED_TRACKS)


class _PullTrack(_Strict):
    participant_id: Annotated[str, Field(pattern=_PARTICIPANT)]
    name: Annotated[str, Field(pattern=_NAME)]


class _Pull(_Op):
    op: Literal["pull"]
    tracks: list[_PullTrack] = Field(min_length=1, max_length=MAX_TRACKS_PER_REQUEST)
    rid: Annotated[str, Field(pattern=_RID)] | None = None


class _Answer(_Op):
    op: Literal["answer"]
    answer: _Sdp


class _Layer(_Op):
    op: Literal["layer"]
    mid: _Mid
    rid: Annotated[str, Field(pattern=_RID)]


class _Close(_Op):
    op: Literal["close"]
    mids: list[_Mid] = Field(min_length=1, max_length=MAX_TRACKS_PER_REQUEST)


class _List(_Op):
    op: Literal["list"]


_LiveRequest = Annotated[
    _Publish | _Pull | _Answer | _Layer | _Close | _List, Field(discriminator="op")
]
_REQUEST = TypeAdapter(_LiveRequest)


def _parse(payload: object) -> _Publish | _Pull | _Answer | _Layer | _Close | _List:
    try:
        return _REQUEST.validate_python(payload)
    except ValidationError as exc:
        raise CodedValueError("invalid live media request", code="invalid_record_request") from exc


def _track_name(participant_id: str, name: str) -> str:
    """A track's name on the media server: unique in the room, as participant ids never
    hold a ``-`` and short names are letters and digits."""
    return f"{participant_id}-{name}"


class _Published(NamedTuple):
    mid: str
    revision: int


@dataclass
class _Person:
    session_id: str
    # The record socket the session belongs to: a reload or a reconnect is a new browser
    # connection, which needs a new media server session.
    connection_id: str | None
    published: dict[str, _Published] = field(default_factory=dict)  # by short name
    pulled: dict[str, tuple[str, str]] = field(default_factory=dict)  # mid -> (who, name)


class LiveRoom:
    """One record room's media server sessions and published tracks."""

    def __init__(self, hub_key: str, provider: LiveMediaProvider) -> None:
        self._hub_key = hub_key
        self._provider = provider
        self._lock = threading.Lock()
        self._people: dict[str, _Person] = {}
        # Bumped whenever someone is forgotten, so a call still running for them can't
        # bring them back once it returns.
        self._epochs: dict[str, int] = {}
        self._revision = 0

    # --- state ------------------------------------------------------------------------------

    def epoch(self, participant_id: str) -> int:
        """How many times this person was forgotten: a command checked against one count is
        refused once it moves, so a removal while it waits can't be undone by it."""
        with self._lock:
            return self._epochs.get(participant_id, 0)

    def _session_for(self, participant_id: str, connection_id: str | None, epoch: int) -> _Person:
        with self._lock:
            if self._epochs.get(participant_id, 0) != epoch:
                raise RecordStateError("participant left")
            person = self._people.get(participant_id)
            if person is not None:
                return person
        # The call runs outside the lock: it can take seconds and nobody else waits on it.
        session_id = self._provider.new_session()
        with self._lock:
            if self._epochs.get(participant_id, 0) != epoch:
                raise RecordStateError("participant left")
            return self._people.setdefault(participant_id, _Person(session_id, connection_id))

    def _person(self, participant_id: str) -> _Person:
        with self._lock:
            person = self._people.get(participant_id)
        if person is None:
            raise CodedValueError("publish or pull first", code="invalid_record_request")
        return person

    def _current(self, participant_id: str, person: _Person, epoch: int) -> bool:
        """Whether a call's person is still the one it ran for. Call with the lock held."""
        return (
            self._people.get(participant_id) is person
            and self._epochs.get(participant_id, 0) == epoch
        )

    def _left(self, person: _Person, mids: Sequence[str]) -> RecordStateError:
        """Their person was forgotten while the call ran: what it set up closes in the
        background. Call without the lock."""
        _close_later(self._provider, person.session_id, list(mids))
        return RecordStateError("participant left")

    @staticmethod
    def _revisions(person: _Person) -> Mapping[str, int]:
        return {name: track.revision for name, track in sorted(person.published.items())}

    def published(self) -> Mapping[str, Mapping[str, int]]:
        with self._lock:
            return {
                who: self._revisions(person)
                for who, person in self._people.items()
                if person.published
            }

    def _announce(self, participant_id: str, tracks: Mapping[str, int]) -> None:
        event: LiveTracksEvent = {
            "plane": "record",
            "type": "LiveTracks",
            "participant_id": participant_id,
            "tracks": tracks,
        }
        get_hub().publish(self._hub_key, event)

    # --- commands ---------------------------------------------------------------------------

    def handle(
        self,
        participant_id: str,
        role: RecordRole,
        payload: object,
        *,
        connection_id: str | None = None,
        roster: Set[str] | None = None,
        epoch: int | None = None,
    ) -> LiveEcho:
        """Run one ``Live`` command. ``roster`` holds who is in the room and not removed;
        ``epoch`` is this person's count when the room checked them."""
        request = _parse(payload)
        socket = connection_id or ""
        if request.peer is not None:
            connection_id = f"{socket}/{request.peer}"
        with self._lock:
            if epoch is not None and self._epochs.get(participant_id, 0) != epoch:
                raise RecordStateError("participant removed")
            held = self._people.get(participant_id)
        if held is not None and held.connection_id != connection_id:
            # The newest browser connection to publish or pull takes over (a reload, a
            # reconnect, another host tab); an older one can no longer change anything. A
            # restart on the same socket also takes over with the list it starts with.
            restarted = (held.connection_id or "").rpartition("/")[0] == socket
            if isinstance(request, _Publish | _Pull) or (restarted and isinstance(request, _List)):
                self.drop(participant_id)
            elif not isinstance(request, _List):
                raise RecordStateError("stale_connection")
        start = self.epoch(participant_id)
        echo: LiveEcho = {
            "plane": "record",
            "type": "Echo",
            "command_type": "Live",
            "participant_id": participant_id,
            "op": request.op,
        }
        if request.request_id is not None:
            echo["request_id"] = request.request_id
        if isinstance(request, _Publish):
            if role == "producer":
                raise RecordAuthzError("producers only watch and listen")
            return self._publish(echo, participant_id, connection_id, request, start)
        if isinstance(request, _Pull):
            return self._pull(echo, participant_id, connection_id, request, roster, start)
        if isinstance(request, _Answer):
            person = self._person(participant_id)
            self._provider.renegotiate(person.session_id, request.answer)
            return echo
        if isinstance(request, _Layer):
            person = self._person(participant_id)
            if request.mid not in person.pulled:
                raise CodedValueError("not a received track", code="invalid_record_request")
            self._provider.set_layer(person.session_id, request.mid, request.rid)
            return echo
        if isinstance(request, _Close):
            self._close(participant_id, request.mids, start)
            return echo
        echo["published"] = self.published()
        return echo

    def _publish(
        self,
        echo: LiveEcho,
        participant_id: str,
        connection_id: str | None,
        request: _Publish,
        epoch: int,
    ) -> LiveEcho:
        names = [t.name for t in request.tracks]
        mids = [t.mid for t in request.tracks]
        if len(set(names)) != len(names) or len(set(mids)) != len(mids):
            raise CodedValueError("track names and mids repeat", code="invalid_record_request")
        with self._lock:
            held = self._people.get(participant_id)
            already = set(held.published) if held is not None else set()
        if len(already | set(names)) > MAX_PUBLISHED_TRACKS:
            raise CodedValueError("close tracks before publishing more", code=REFUSED_CODE)
        person = self._session_for(participant_id, connection_id, epoch)
        result = self._provider.push_tracks(
            person.session_id,
            request.offer,
            [
                {"mid": t.mid, "track_name": _track_name(participant_id, t.name)}
                for t in request.tracks
            ],
        )
        replaced: list[str] = []
        with self._lock:
            current = self._current(participant_id, person, epoch)
            if current:
                for track in request.tracks:
                    old = person.published.get(track.name)
                    if old is not None and old.mid != track.mid:
                        replaced.append(old.mid)  # the same name on a new transceiver
                    self._revision += 1
                    person.published[track.name] = _Published(track.mid, self._revision)
                revisions = self._revisions(person)
        if not current:
            raise self._left(person, mids)
        _close_later(self._provider, person.session_id, replaced)
        self._announce(participant_id, revisions)
        return self._with_result(
            echo, result, [{"mid": t.mid, "name": t.name} for t in request.tracks]
        )

    def _pull(
        self,
        echo: LiveEcho,
        participant_id: str,
        connection_id: str | None,
        request: _Pull,
        roster: Set[str] | None,
        epoch: int,
    ) -> LiveEcho:
        wanted: list[RemoteTrack] = []
        with self._lock:
            for track in request.tracks:
                if track.participant_id == participant_id:
                    raise CodedValueError(
                        "cannot receive your own track", code="invalid_record_request"
                    )
                publisher = self._people.get(track.participant_id)
                if (
                    publisher is None
                    or track.name not in publisher.published
                    or (roster is not None and track.participant_id not in roster)
                ):
                    raise CodedValueError("That live track has stopped.", code=GONE_CODE)
                wanted.append(
                    {
                        "session_id": publisher.session_id,
                        "track_name": _track_name(track.participant_id, track.name),
                    }
                )
            held = self._people.get(participant_id)
            if held is not None and len(held.pulled) + len(wanted) > MAX_PULLED_TRACKS:
                raise CodedValueError("close tracks before receiving more", code=REFUSED_CODE)
        person = self._session_for(participant_id, connection_id, epoch)
        result = self._provider.pull_tracks(person.session_id, wanted, preferred_rid=request.rid)
        by_name = {_track_name(t.participant_id, t.name): t for t in request.tracks}
        tracks: list[LiveTrackWire] = []
        with self._lock:
            current = self._current(participant_id, person, epoch)
            for got in result.tracks if current else ():
                source = by_name.get(got.track_name)
                if source is None or not got.mid:
                    continue
                person.pulled[got.mid] = (source.participant_id, source.name)
                tracks.append(
                    {"mid": got.mid, "name": source.name, "participant_id": source.participant_id}
                )
        if not current:
            raise self._left(person, [t.mid for t in result.tracks if t.mid])
        return self._with_result(echo, result, tracks)

    def _close(self, participant_id: str, mids: Sequence[str], epoch: int) -> None:
        person = self._person(participant_id)
        with self._lock:
            own = {track.mid: name for name, track in person.published.items()}
            unknown = [mid for mid in mids if mid not in own and mid not in person.pulled]
        if unknown:
            raise CodedValueError("not one of your tracks", code="invalid_record_request")
        self._provider.close_tracks(person.session_id, list(dict.fromkeys(mids)))
        stopped = False
        with self._lock:
            if not self._current(participant_id, person, epoch):
                return  # forgotten while the call ran: the room already heard
            for mid in mids:
                person.pulled.pop(mid, None)
                if mid in own and person.published.pop(own[mid], None) is not None:
                    stopped = True
            revisions = self._revisions(person)
        if stopped:
            self._announce(participant_id, revisions)

    @staticmethod
    def _with_result(echo: LiveEcho, result: TracksResult, tracks: list[LiveTrackWire]) -> LiveEcho:
        if result.sdp_type is not None and result.sdp is not None:
            echo["sdp_type"] = result.sdp_type
            echo["sdp"] = result.sdp
        echo["renegotiate"] = result.requires_renegotiation
        echo["tracks"] = tracks
        return echo

    def drop(self, participant_id: str) -> None:
        """Forget someone (they left, were removed, or opened a new connection): tell the room
        their tracks stopped and close them on the media server in the background, never
        under the room's lock."""
        with self._lock:
            person = self._people.pop(participant_id, None)
            self._epochs[participant_id] = self._epochs.get(participant_id, 0) + 1
        if person is None:
            return
        if person.published:
            self._announce(participant_id, {})
        mids = [track.mid for track in person.published.values()]
        _close_later(self._provider, person.session_id, [*mids, *person.pulled])


def _close_later(provider: LiveMediaProvider, session_id: str, mids: list[str]) -> None:
    if mids:
        threading.Thread(
            target=_close_quietly,
            args=(provider, session_id, mids),
            name="record-live-close",
            daemon=True,
        ).start()


def _close_quietly(provider: LiveMediaProvider, session_id: str, mids: list[str]) -> None:
    for start in range(0, len(mids), MAX_TRACKS_PER_REQUEST):
        try:
            provider.close_tracks(session_id, mids[start : start + MAX_TRACKS_PER_REQUEST])
        except CodedValueError as exc:
            log.info("Media server close after a leave failed: %s", exc.code)
            return


# --- the host's rooms ---------------------------------------------------------------------

_LOCK = threading.Lock()
_ROOMS: dict[str, tuple[str, LiveRoom]] = {}  # hub key -> (room session id, room)
_PROVIDER: list[LiveMediaProvider | None] = []  # empty until read from the settings


def live_media_provider() -> LiveMediaProvider | None:
    """The configured media server, read once per process; ``None`` means browser-to-browser."""
    with _LOCK:
        if not _PROVIDER:
            config = live_media_settings()
            _PROVIDER.append(CloudflareSfu(config) if config.uses_media_server else None)
        return _PROVIDER[0]


def live_room(hub_key: str, room_session_id: str) -> LiveRoom | None:
    """This room's live media state, ``None`` with no media server; a new room (a remint)
    starts with none."""
    provider = live_media_provider()
    if provider is None:
        return None
    with _LOCK:
        held = _ROOMS.get(hub_key)
        if held is None or held[0] != room_session_id:
            held = (room_session_id, LiveRoom(hub_key, provider))
            _ROOMS[hub_key] = held
        return held[1]


def answer(
    room: LiveRoom | None,
    participant_id: str,
    role: RecordRole,
    payload: object,
    connection_id: str | None,
    roster: Set[str] | None,
    epoch: int,
) -> LiveEcho:
    """Run a ``Live`` command for the record socket. A refusal comes back as the command's own
    reply, with its code and the guest's copy, so the browser can tell which request failed;
    a permission refusal still raises."""
    try:
        if room is None:
            raise CodedValueError("This room connects people directly.", code=OFF_CODE)
        return room.handle(
            participant_id, role, payload, connection_id=connection_id, roster=roster, epoch=epoch
        )
    except CodedError as exc:
        return refusal(participant_id, payload, exc)


def live_request_id(payload: object) -> str | None:
    """A ``Live`` request's ``request_id`` when it is well formed, to answer a refusal with, so
    the browser can tell which of its requests failed."""
    if isinstance(payload, Mapping):
        request_id = payload.get("request_id")
        if isinstance(request_id, str) and re.fullmatch(_REQUEST_ID, request_id):
            return request_id
    return None


def refusal(participant_id: str, payload: object, exc: CodedError) -> LiveEcho:
    echo: LiveEcho = {
        "plane": "record",
        "type": "Echo",
        "command_type": "Live",
        "participant_id": participant_id,
        "error": {"code": exc.code, "detail": exc.guest_message()},
    }
    request_id = live_request_id(payload)
    if request_id is not None:
        echo["request_id"] = request_id
    if isinstance(payload, Mapping):
        op = payload.get("op")
        if isinstance(op, str) and op in _OPS:
            echo["op"] = _OPS[op]
    return echo


def drop_live_person(hub_key: str, room_session_id: str, participant_id: str) -> None:
    """Called when someone leaves the room for good."""
    with _LOCK:
        held = _ROOMS.get(hub_key)
    if held is not None and held[0] == room_session_id:
        held[1].drop(participant_id)


def set_live_media_provider_for_tests(provider: LiveMediaProvider | None) -> None:
    with _LOCK:
        _PROVIDER[:] = [provider]
        _ROOMS.clear()


def reset_live_media_for_tests() -> None:
    reset_live_media_settings_for_tests()
    with _LOCK:
        _PROVIDER.clear()
        _ROOMS.clear()
