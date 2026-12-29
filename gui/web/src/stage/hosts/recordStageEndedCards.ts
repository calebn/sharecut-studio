import type { LandConflictMode, RecordSessionSummary } from "../../record";
import type { ProjectView } from "../../types/project";
import type { EndedSessionCardProps } from "./EndedSessionCard";
import { movableParticipants, sessionHandoff } from "./recordRemapModel";
import type { HeldVideoTarget } from "./useUnusedVideoActions";

type Handoff = NonNullable<ReturnType<typeof sessionHandoff>>;

export type BuildEndedSessionCardsInput = {
  /** The session feed's time. */
  readonly now: number;
  readonly displayedSessions: readonly RecordSessionSummary[];
  /** By session id, for the cards that can be dismissed. */
  readonly dismissals: ReadonlyMap<string, () => void>;
  readonly project: ProjectView | null;
  readonly clipTracks: NonNullable<ProjectView["clips"]>["tracks"] | undefined;
  readonly projectTracks: EndedSessionCardProps["tracks"];
  readonly trackNames: ReadonlyMap<string, string>;
  readonly manualCopies: Readonly<Record<string, string>>;
  readonly recoveryBusyKey: string | null;
  readonly remapBusy: boolean;
  readonly tunnel: EndedSessionCardProps["tunnel"];
  readonly tunnelPending: boolean;
  readonly onRemap: (
    session: RecordSessionSummary,
    participantId: string,
    trackId: string,
  ) => Promise<void> | void;
  readonly onNewTrack: (
    session: RecordSessionSummary,
    participantId: string,
  ) => Promise<void> | void;
  readonly onEditSession: (handoff: Handoff) => Promise<void> | void;
  readonly onReviewPickup: (pickupId: string) => Promise<void> | void;
  readonly onRename: (
    session: RecordSessionSummary,
    name: string,
  ) => Promise<void> | void;
  readonly onCopyRecoveryLink: (
    session: RecordSessionSummary,
    participantId: string,
  ) => Promise<void> | void;
  readonly onRevokeRecoveryLink: (
    session: RecordSessionSummary,
    participantId: string,
  ) => Promise<void> | void;
  readonly onResolveConflict: (
    session: RecordSessionSummary,
    participantId: string,
    mode: LandConflictMode,
  ) => Promise<void> | void;
  readonly onStopAddingAudio: (
    sessionId: string,
    participantId: string,
    name: string,
  ) => Promise<void> | void;
  readonly onAddVideo: (target: HeldVideoTarget) => Promise<void> | void;
  readonly onDeleteVideo: (target: HeldVideoTarget) => Promise<void> | void;
  readonly onShowVideo: (target: HeldVideoTarget) => Promise<void> | void;
};

/** Maps displayed ended sessions into `EndedSessionCard` view props. */
export function buildEndedSessionCards(
  input: BuildEndedSessionCardsInput,
): EndedSessionCardProps[] {
  const {
    displayedSessions,
    dismissals,
    now,
    project,
    clipTracks,
    projectTracks,
    trackNames,
    manualCopies,
    recoveryBusyKey,
    remapBusy,
    tunnel,
    tunnelPending,
  } = input;

  return displayedSessions.map((cardSession) => {
    const cardMovable = cardSession.landed
      ? movableParticipants(
          clipTracks,
          cardSession.session_id,
          cardSession.participants.map((p) => p.participant_id),
        )
      : undefined;
    const cardHandoff = cardSession.landed
      ? sessionHandoff(clipTracks, cardSession.session_id)
      : null;
    const cardPickup =
      (project?.session_suggestions ?? []).find(
        (s) => s.session_id === cardSession.session_id,
      ) ?? null;
    const prefix = `${cardSession.session_id}:`;
    const cardManualCopies: Record<string, string> = {};
    for (const [key, value] of Object.entries(manualCopies)) {
      if (key.startsWith(prefix)) {
        cardManualCopies[key.slice(prefix.length)] = value;
      }
    }
    const cardBusyId = recoveryBusyKey?.startsWith(prefix)
      ? recoveryBusyKey.slice(prefix.length)
      : null;
    const onVideo =
      (act: (target: HeldVideoTarget) => Promise<void> | void) =>
      (
        participantId: string,
        name: string,
        segments: HeldVideoTarget["segments"],
      ) =>
        void act({
          sessionId: cardSession.session_id,
          participantId,
          name,
          segments,
        });
    return {
      onAddVideo: onVideo(input.onAddVideo),
      onDeleteVideo: onVideo(input.onDeleteVideo),
      onShowVideo: onVideo(input.onShowVideo),
      onDismiss: dismissals.get(cardSession.session_id),
      session: cardSession,
      now,
      trackNames,
      tracks: projectTracks,
      movable: cardMovable,
      busy: remapBusy,
      onRemap: (participantId, trackId) =>
        void input.onRemap(cardSession, participantId, trackId),
      onNewTrack: (participantId) =>
        void input.onNewTrack(cardSession, participantId),
      onEdit: cardHandoff
        ? () => void input.onEditSession(cardHandoff)
        : undefined,
      onReviewPickup: cardPickup
        ? () => void input.onReviewPickup(cardPickup.id)
        : undefined,
      onRename: (name) => void input.onRename(cardSession, name),
      hasClips: cardHandoff !== null,
      tunnel,
      tunnelPending,
      recoveryBusyId: cardBusyId,
      manualCopyByParticipant:
        Object.keys(cardManualCopies).length > 0 ? cardManualCopies : undefined,
      onCopyRecoveryLink: (participantId) =>
        void input.onCopyRecoveryLink(cardSession, participantId),
      onRevokeRecoveryLink: (participantId) =>
        void input.onRevokeRecoveryLink(cardSession, participantId),
      onResolveConflict: (participantId, mode) =>
        void input.onResolveConflict(cardSession, participantId, mode),
      onStopAddingAudio: (participantId, name) =>
        void input.onStopAddingAudio(
          cardSession.session_id,
          participantId,
          name,
        ),
    };
  });
}
