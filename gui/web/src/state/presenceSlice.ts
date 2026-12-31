import type { StateCreator } from "zustand";
import { identityOf } from "../presence/personIdentity";
import {
  applyPresenceDelta as applyPresenceDeltaToRoster,
  EMPTY_ROSTER,
  rosterEntry,
  rosterFromList,
  type SessionRoster,
} from "../presence/roster";
import { selectionToWire, wireSelectionPatch } from "../session/wire";
import { guestHearsMixOnly } from "../shareMode";
import type { LinkedReveal } from "../types/project";
import type { SessionState, ViewerSessionSnapshot } from "../types/session";
import { toastCopy } from "../utils/toastCatalog";
import {
  type AgentAudition,
  ownHearing,
  sessionHearingPatch,
  silentAgentTrack,
} from "./agentAudition";
import { effectiveChosen } from "./playbackSpeed";
import { selectionPatch } from "./selectionSlice";
import { FOLLOW_ON_RECORD_REASON } from "./transportAvailability";
import {
  episodeTransportBlocked,
  playStartPatch,
  unshuttledRate,
} from "./transportSlice";
import type { DawState, DawStore } from "./types";

type PresenceSlice = Pick<
  DawStore,
  | "sessionClients"
  | "sessionRosterVersion"
  | "setSessionClients"
  | "sessionRosterLive"
  | "setSessionRosterOffline"
  | "followedLeftClientIds"
  | "applyPresenceDelta"
  | "localClientId"
  | "setLocalClientId"
  | "followingClientId"
  | "followingName"
  | "followingSrName"
  | "followDegraded"
  | "setFollowDegraded"
  | "transcriptViewAnchor"
  | "setTranscriptViewAnchor"
  | "transcriptScrollRequest"
  | "setTranscriptScrollRequest"
  | "playbackRate"
  | "setPlaybackRate"
  | "startFollow"
  | "stopFollow"
  | "lastAppliedRevision"
  | "lastAppliedCommandId"
  | "lastAppliedAgentSelectionSeq"
  | "lastAppliedAgentAuditionSeq"
  | "agentAudition"
  | "suppressPublish"
  | "pendingWireSelection"
  | "pendingWireReveal"
  | "remoteSelectionRevision"
  | "adoptRemoteSelection"
  | "_suppressTimer"
  | "applyAgentSession"
  | "buildViewerSnapshot"
>;

const AGENT_REVEAL: LinkedReveal = { shownOn: [] };

function remoteSelectionPatch(
  state: Pick<
    DawStore,
    | "selection"
    | "inspectorKey"
    | "pendingRefineGate"
    | "linkedReveal"
    | "stage"
    | "playheadSec"
  >,
  wire: ReturnType<typeof wireSelectionPatch>,
  revision: number,
) {
  return {
    ...selectionPatch(
      state.selection,
      wire.selection,
      state.inspectorKey,
      state.pendingRefineGate,
      AGENT_REVEAL,
      state,
    ),
    pendingWireSelection: wire.pendingWireSelection,
    pendingWireReveal: wire.pendingWireSelection ? AGENT_REVEAL : null,
    remoteSelectionRevision: revision + 1,
  };
}

function rosterPatch(roster: SessionRoster, sessionRosterVersion: number) {
  return { sessionClients: roster, sessionRosterVersion };
}

/** Session state tied to one project; `hydrate` clears it when the project path changes. */
export function presenceProjectInitial() {
  return {
    sessionClients: EMPTY_ROSTER,
    sessionRosterVersion: 0,
    sessionRosterLive: false,
    followedLeftClientIds: [] as string[],
    localClientId: null as string | null,
    followingClientId: null as string | null,
    followingName: null as string | null,
    followingSrName: null as string | null,
    followDegraded: {} as DawState["followDegraded"],
    transcriptViewAnchor: null as string | null,
    transcriptScrollRequest: null as string | null,
    playbackRate: 1,
    lastAppliedRevision: 0,
    lastAppliedCommandId: null as string | null,
    lastAppliedAgentSelectionSeq: 0,
    lastAppliedAgentAuditionSeq: 0,
    agentAudition: null as AgentAudition | null,
  };
}

export const createPresenceSlice: StateCreator<
  DawStore,
  [],
  [],
  PresenceSlice
> = (set, get) => ({
  ...presenceProjectInitial(),
  setSessionClients: (clients, rosterVersion) =>
    set((s) => ({
      ...rosterPatch(
        rosterFromList(clients, s.sessionClients),
        rosterVersion ?? s.sessionRosterVersion,
      ),
      sessionRosterLive: true,
    })),
  setSessionRosterOffline: () => set({ sessionRosterLive: false }),
  applyPresenceDelta: (authorClientId, changes, rosterVersion) => {
    const s = get();
    const result = applyPresenceDeltaToRoster(
      s.sessionClients,
      s.sessionRosterVersion,
      authorClientId,
      changes,
      rosterVersion,
    );
    if (result.outcome === "applied") {
      set(rosterPatch(result.roster, result.version));
    }
    return result.outcome === "resync";
  },
  setLocalClientId: (localClientId) => set({ localClientId }),
  setFollowDegraded: (followDegraded) => set({ followDegraded }),
  setTranscriptViewAnchor: (transcriptViewAnchor) =>
    set({ transcriptViewAnchor }),
  setTranscriptScrollRequest: (transcriptScrollRequest) =>
    set({ transcriptScrollRequest }),
  setPlaybackRate: (playbackRate) => {
    if (get().playbackRate !== playbackRate) {
      set({ playbackRate });
    }
  },
  startFollow: (clientId) => {
    const s = get();
    if (episodeTransportBlocked(s)) {
      s.announceStatus(FOLLOW_ON_RECORD_REASON, { toast: false });
      return;
    }
    if (!rosterEntry(s.sessionClients, clientId)) {
      return;
    }
    const { name, srName } = identityOf(s, clientId);
    set({
      followingClientId: clientId,
      followingName: name,
      followingSrName: srName,
    });
    get().announceStatus(toastCopy("presence.following", srName), {
      toast: false,
    });
  },
  stopFollow: (reason) => {
    const { followingClientId, followingSrName } = get();
    if (followingClientId == null) {
      return;
    }
    const leader =
      followingSrName ?? identityOf(get(), followingClientId).srName;
    set({
      followingClientId: null,
      followingName: null,
      followingSrName: null,
      playbackRate: effectiveChosen(get()),
      followDegraded: {},
      ...(reason === "left"
        ? {
            followedLeftClientIds: [
              ...get().followedLeftClientIds,
              followingClientId,
            ],
          }
        : {}),
    });
    const text =
      reason === "left"
        ? toastCopy("presence.leaderLeft", leader)
        : toastCopy("presence.stoppedFollowing");
    get().announceStatus(text, { toast: false });
  },
  // --- session publish ---
  suppressPublish: false,
  pendingWireSelection: null,
  pendingWireReveal: null,
  remoteSelectionRevision: 0,
  adoptRemoteSelection: (
    adopted,
    pendingWireSelection = null,
    pendingWireReveal = null,
  ) =>
    set((s) => ({
      ...selectionPatch(
        s.selection,
        adopted,
        s.inspectorKey,
        s.pendingRefineGate,
        pendingWireReveal,
        s,
      ),
      pendingWireSelection,
      pendingWireReveal: pendingWireSelection ? pendingWireReveal : null,
      remoteSelectionRevision: s.remoteSelectionRevision + 1,
    })),
  _suppressTimer: null,
  applyAgentSession: (state: SessionState) => {
    const prev = get()._suppressTimer;
    if (prev != null) {
      window.clearTimeout(prev);
    }
    const timer = window.setTimeout(() => {
      set({ suppressPublish: false, _suppressTimer: null });
    }, 1200);
    const fromAgent = (state.last_role ?? state.origin) === "agent";
    const agentSelectionSeq = state.agent_selection_seq ?? 0;
    const adoptSelection =
      fromAgent &&
      state.selection !== undefined &&
      agentSelectionSeq > get().lastAppliedAgentSelectionSeq;
    const playing =
      fromAgent && Boolean(state.is_playing) && !episodeTransportBlocked(get());
    const hear = guestHearsMixOnly(get().guestMode)
      ? { auditionMode: "mix" as const }
      : sessionHearingPatch(get(), state, playing);
    // Only agents may remotely drive transport. Viewer echoes/polls update
    // selection-ish fields without stomping local play/pause or auto-stop.
    // Guests hear Full mix only — never copy host audition / mute / solo maps.
    if (fromAgent) {
      const hasPlayhead =
        typeof state.playhead_sec === "number" &&
        Number.isFinite(state.playhead_sec);
      set({
        suppressPublish: true,
        _suppressTimer: timer,
        lastAppliedRevision: state.server_seq,
        lastAppliedCommandId: state.last_command_id,
        ...(hasPlayhead
          ? {
              playheadSec: state.playhead_sec,
              playheadSeekRevision: get().playheadSeekRevision + 1,
              ...playStartPatch(get(), playing, state.playhead_sec),
            }
          : {}),
        lastAgentQuery: state.query,
        sessionRegion: state.region,
        playUntilSec: state.region && playing ? state.region.end_sec : null,
        isPlaying: playing,
        ...(playing ? {} : unshuttledRate(get())),
        sourcePreview: null,
        sourcePreviewGeneration: get().sourcePreviewGeneration + 1,
        ...hear,
        ...(adoptSelection
          ? {
              ...remoteSelectionPatch(
                get(),
                wireSelectionPatch(state.selection, get().project),
                get().remoteSelectionRevision,
              ),
              lastAppliedAgentSelectionSeq: agentSelectionSeq,
            }
          : {}),
        ...(state.clients
          ? rosterPatch(
              rosterFromList(state.clients, get().sessionClients),
              state.roster_version ?? get().sessionRosterVersion,
            )
          : {}),
      });
      const silent = "agentAudition" in hear && silentAgentTrack(get());
      if (silent) {
        get().announceStatus(toastCopy("session.agentTrackMuted", silent));
      }
      return;
    }
    // Every tab keeps its own selection, host or guest. Only an agent's
    // selection (above) or Follow moves it.
    set({
      suppressPublish: true,
      _suppressTimer: timer,
      lastAppliedRevision: state.server_seq,
      lastAppliedCommandId: state.last_command_id,
      ...hear,
      ...(state.clients
        ? rosterPatch(
            rosterFromList(state.clients, get().sessionClients),
            state.roster_version ?? get().sessionRosterVersion,
          )
        : {}),
    });
  },
  buildViewerSnapshot: (): ViewerSessionSnapshot => {
    const s = { ...get(), ...ownHearing(get()) };
    const source =
      s.auditionMode === "mix"
        ? "premix"
        : s.auditionMode === "fx"
          ? "processed"
          : "track";
    const snap: ViewerSessionSnapshot = {
      audition_mode: s.auditionMode,
      region: s.sessionRegion,
      source,
      track_id: Object.keys(s.soloTracks).find((k) => s.soloTracks[k]) ?? null,
      query: s.lastAgentQuery,
      selection: selectionToWire(s.selection, s.project?.envelopes),
      viewer_mute: s.viewerMute,
      solo_tracks: s.soloTracks,
      ack_command_id: s.lastAppliedCommandId,
    };
    if (s.followingClientId == null) {
      snap.playhead_sec = s.playheadSec;
      snap.is_playing = s.isPlaying;
    }
    return snap;
  },
});
