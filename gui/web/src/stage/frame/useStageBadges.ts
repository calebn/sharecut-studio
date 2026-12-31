import { useEffect, useMemo } from "react";
import { shallow } from "zustand/shallow";
import {
  anyNeedsAttention,
  useHostRoomSelector,
  useHostVideoTrouble,
  useMutedSpeech,
  useRecordHostStore,
} from "../../record";
import {
  isTranscriptCheckOpen,
  reviewCountOf,
  unsureCountOf,
} from "../../review/reviewItems";
import { useHostTranscriptCheck } from "../../review/transcriptCheckCache";
import { canReviewPendingEdit, isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import type { RecordBadge, StageBadge } from "../../system/StageBadgeViews";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type { StageId } from "../../types/stage";
import { isPipelineKindJob, isPipelineSlotBusy } from "../../utils/pipeline";
import { toastCopy } from "../../utils/toastCatalog";
import { recordBadge } from "./recordBadge";
import { useDeliverBadge } from "./useDeliverBadge";

type StageBadgeInput = {
  pipelineJob: PipelineJobSnapshot | null;
  activityJob: PipelineJobSnapshot | null;
  /** Pending edits waiting on a decision. */
  pendingReviewCount: number;
  /** Open host transcript check (+1 when pending and not clear). */
  openTranscriptCheckCount: number;
  /** Open host unsure words waiting on review. */
  unsureWordCount: number;
  /** Comments nobody has resolved. */
  openCommentCount: number;
  recordAttention: boolean;
  /** Whether the export folder holds a current audio file, an older one, or none. */
  deliver?: StageBadge;
};

/**
 * What each stage tab says without being opened: Prepare while a job runs or
 * after one failed, Review while anything waits on a decision. Record shows
 * its room badge (`useRecordBadge`, which also says "Mic on" off-stage in an
 * open room) and, when the mic or the recording
 * needs the host from another stage, a failed dot; Deliver shows a check while an
 * export is current and a dot once an edit has left it behind (`useDeliverBadge`).
 */
function stageBadges(
  input: StageBadgeInput,
): Partial<Record<StageId, StageBadge>> {
  const badges: Partial<Record<StageId, StageBadge>> = {};
  const job = input.activityJob ?? input.pipelineJob;
  const agentRunRanNothing = job?.agent_run && job.steps.length === 0;
  if (isPipelineSlotBusy(job)) {
    badges.prepare = { kind: "running" };
  } else if (
    job?.status === "error" &&
    isPipelineKindJob(job) &&
    !agentRunRanNothing
  ) {
    badges.prepare = { kind: "failed" };
  }
  if (input.recordAttention) {
    badges.record = { kind: "failed" };
  }
  const waiting =
    input.pendingReviewCount +
    input.openTranscriptCheckCount +
    input.unsureWordCount +
    input.openCommentCount;
  if (waiting > 0) {
    badges.review = { kind: "needs-you", count: waiting };
  }
  if (input.deliver) {
    badges.deliver = input.deliver;
  }
  return badges;
}

export function useStageBadges(): Partial<Record<StageId, StageBadge>> {
  const onRecord = useDawStore((s) => s.stage === "record");
  const currentProjectPath = useDawStore((s) => s.projectPath);
  const micLost = useHostRoomSelector(
    (room) => room?.micLossNeedsAttention ?? false,
    Object.is,
  );
  const otherAttention = useHostRoomSelector(
    (room) => room?.captureUnavailable || room?.noAudioNeedsAttention || false,
    Object.is,
  );
  const recoveryAttention = useRecordHostStore(
    (s) =>
      s.recoverySessionsProject === currentProjectPath &&
      anyNeedsAttention(
        s.recoverySessions,
        s.recoveryInboxOther,
        s.recoveryNow,
      ),
  );
  const recordAttention =
    !onRecord && (micLost || otherAttention || recoveryAttention);
  const announceStatus = useDawStore((s) => s.announceStatus);
  const micLostAway = !onRecord && micLost;
  useEffect(() => {
    if (micLostAway) {
      announceStatus(toastCopy("record.micStopped"));
    }
  }, [micLostAway, announceStatus]);
  const videoLostAway = useHostVideoTrouble() && !onRecord;
  useEffect(() => {
    if (videoLostAway) {
      announceStatus(toastCopy("record.videoStopped"));
    }
  }, [videoLostAway, announceStatus]);
  const deliver = useDeliverBadge();
  const {
    pipelineJob,
    activityJob,
    projectPath,
    projectEpoch,
    historyHeadId,
    isHost,
    isShareWithPendingReview,
    comments,
    pendingEdits,
    impactPendingReviewCount,
    sessionSuggestionCount,
    utterances,
    transcriptWordsReady,
  } = useDaw((s) => {
    const isHost = !isShareProjectKey(s.projectPath) && s.guestMode === null;
    const isShareWithPendingReview =
      isShareProjectKey(s.projectPath) &&
      canReviewPendingEdit(s.projectPath, s.shareCapabilities);
    return {
      pipelineJob: s.pipelineJob,
      activityJob: s.activityJob,
      projectPath: s.projectPath,
      projectEpoch: s.projectEpoch,
      historyHeadId: s.project?.history.head_id ?? null,
      isHost,
      isShareWithPendingReview,
      comments: s.project?.comments,
      pendingEdits: s.project?.pending_edits,
      impactPendingReviewCount:
        s.project?.edit_impact.pending_review_count ?? 0,
      // Staged record sessions are Pickups in the host's queue only.
      sessionSuggestionCount: isHost
        ? (s.project?.session_suggestions?.length ?? 0)
        : 0,
      utterances: s.project?.transcript?.utterances,
      transcriptWordsReady:
        s.project?.meta?.hydration?.transcript_words !== false,
    };
  });
  const pendingReviewCount = useMemo(
    () =>
      (isShareWithPendingReview
        ? reviewCountOf(pendingEdits ?? [], true)
        : impactPendingReviewCount) + sessionSuggestionCount,
    [
      isShareWithPendingReview,
      pendingEdits,
      impactPendingReviewCount,
      sessionSuggestionCount,
    ],
  );
  const openCommentCount = useMemo(() => {
    if (!comments) return 0;
    let open = 0;
    for (const comment of comments) {
      if (!comment.resolved) open += 1;
    }
    return open;
  }, [comments]);
  const transcriptCheck = useHostTranscriptCheck(
    isHost,
    projectPath,
    projectEpoch,
    historyHeadId,
  );
  const unsureWordCount = useMemo(
    () =>
      isHost && transcriptWordsReady
        ? unsureCountOf(pendingEdits ?? [], utterances ?? [])
        : 0,
    [isHost, transcriptWordsReady, pendingEdits, utterances],
  );
  const openTranscriptCheckCount =
    isHost && isTranscriptCheckOpen(transcriptCheck, utterances) ? 1 : 0;
  return stageBadges({
    pipelineJob,
    activityJob,
    pendingReviewCount,
    openTranscriptCheckCount,
    unsureWordCount,
    openCommentCount,
    recordAttention,
    deliver,
  });
}

/**
 * The Record item's room badge: the take, saving, people waiting or an alert,
 * else "Mic on" while the host mic is live and the stage is elsewhere. Away
 * from Record it also says that the host's camera is on.
 */
export function useRecordBadge(): RecordBadge {
  const away = useDawStore((s) => s.stage !== "record");
  const captureHealth = useRecordHostStore((s) => s.captureHealth);
  const receivedAtMs = useRecordHostStore((s) => s.receivedAtMs);
  const dropped = useRecordHostStore((s) => s.dropped);
  const staleLinks = useRecordHostStore((s) => s.peerStaleLinks);
  const cantHear = useRecordHostStore((s) => s.peerCantHear);
  const cameraOn = useRecordHostStore((s) => s.hostCamera.on);
  const videoTrouble = useHostVideoTrouble();
  const mic = useHostRoomSelector(
    (room) => ({
      stream: room?.capture.stream ?? null,
      muted: room?.host?.muted ?? false,
      counting: room?.state === "recording",
      onAir: room?.state === "recording" || room?.state === "paused",
    }),
    shallow,
  );
  const mutedSpeech = useMutedSpeech(away ? mic.stream : null, {
    muted: mic.muted,
    counting: mic.counting,
    onAir: mic.onAir,
  });
  return useHostRoomSelector(
    (room): RecordBadge =>
      room
        ? recordBadge(room, {
            captureHealth,
            receivedAtMs,
            dropped,
            cameraOn,
            videoTrouble,
            away,
            mutedSpeech,
            staleLinks,
            cantHear,
          })
        : { kind: "idle" },
    shallow,
  );
}
