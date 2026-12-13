import { flushSync } from "react-dom";
import { patchComment } from "../api";
import { seekLimitSec } from "../audio/proxyMath";
import { isFrozenReviewKey } from "../frozenReview";
import { followCapsOf, planGoTo } from "../presence/goToPlan";
import { withSettledPreviewTransport } from "../presence/previewTransportPublication";
import { rosterEntry } from "../presence/roster";
import { canManageProjects, guestHearsMixOnly } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { playbackSpeedRefusal } from "../state/playbackSpeed";
import {
  FOLLOW_ON_RECORD_REASON,
  transportAvailability,
} from "../state/transportAvailability";
import { episodeTransportBlocked } from "../state/transportSlice";
import type { AuditionMode } from "../state/types";
import type { LinkedReveal } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { GUESTS_HEAR_FULL_MIX } from "../utils/auditionModes";
import { clampToSession, playheadNudgeStepSec } from "../utils/time";
import { toastCopy } from "../utils/toastCatalog";
import { registerCommand } from "./execute";
import { seekReveal } from "./seek";
import {
  REVERSE_PUBLISHED_REASON,
  shuttleBack,
  shuttleForward,
} from "./shuttle";
import type { ExecuteResult } from "./types";
import { cancelUserStageSwitch, markUserStageSwitch } from "./userStageSwitch";

// Module scope: HomeScreen re-registers the commands on every mount, which
// replaces the handler; the hold-A restore must outlive that.
let heldFrom: AuditionMode | null = null;

function toggleEpisodePlayback(): ExecuteResult {
  const state = useDawStore.getState();
  const reason = transportAvailability(state).togglePlay;
  if (reason !== undefined) return { status: "disabled", reason };
  state.togglePlaying();
  return { status: "ok" };
}

export function registerNavigationCommands(): void {
  registerCommand("transport.togglePlay", ({ episodeOnly }) => {
    const before = useDawStore.getState();
    if (episodeOnly !== true && before.sourcePreview) {
      if (before.sourcePreview.playing) {
        before.setIsPlaying(false);
        return { status: "ok" };
      }
      return withSettledPreviewTransport(() => {
        // Guest proxy recovery listens for a committed false-to-true episode play edge.
        flushSync(() => before.setIsPlaying(false));
        return toggleEpisodePlayback();
      });
    }
    return toggleEpisodePlayback();
  });

  registerCommand("transport.stop", () => {
    const s = useDawStore.getState();
    const reason = transportAvailability(s).stop;
    if (reason !== undefined) {
      return { status: "disabled", reason };
    }
    s.stopPlayback();
    return { status: "ok" };
  });

  const shuttle = (step: () => void, allowFrozen = true): ExecuteResult => {
    const s = useDawStore.getState();
    const reason = transportAvailability(s).togglePlay;
    if (reason !== undefined) {
      return { status: "disabled", reason };
    }
    if (!allowFrozen && isFrozenReviewKey(s.projectPath)) {
      s.announceStatus(REVERSE_PUBLISHED_REASON, { toast: false });
      return {
        status: "disabled",
        reason: REVERSE_PUBLISHED_REASON,
        told: true,
      };
    }
    s.stopFollow("local");
    if (s.sourcePreview !== null) {
      return withSettledPreviewTransport(() => {
        // Exit owned source preview cleanly with a false->true play edge so timeline proxy resumes.
        flushSync(() => s.setIsPlaying(false));
        step();
        return { status: "ok" };
      });
    }
    step();
    return { status: "ok" };
  };
  registerCommand("transport.cyclePlaybackSpeed", () => {
    const s = useDawStore.getState();
    const why = playbackSpeedRefusal(s);
    if (why !== undefined) {
      s.announceStatus(why, { toast: false });
      return { status: "disabled", reason: why, told: true };
    }
    s.cyclePlaybackSpeed();
    return { status: "ok" };
  });
  registerCommand("transport.shuttleBack", () => shuttle(shuttleBack, false));
  registerCommand("transport.shuttleForward", () => shuttle(shuttleForward));

  registerCommand("transport.seek", (args) => {
    const sec = Number(args.sec);
    if (!Number.isFinite(sec)) {
      return { status: "disabled", reason: "sec must be a number" };
    }
    const s = useDawStore.getState();
    const duration = seekLimitSec(s.project);
    const at = clampToSession(sec, duration);
    const tag = (args.reveal as LinkedReveal | null | undefined) ?? null;
    s.setPlayheadSec(at, "seek", seekReveal(s, at, tag));
    s.setPlayUntilSec(null);
    return { status: "ok" };
  });

  const AUDITION = new Set(["mix", "fx", "raw"]);
  registerCommand("transport.audition", (args) => {
    const mode = args.mode;
    if (typeof mode !== "string" || !AUDITION.has(mode)) {
      return { status: "disabled", reason: "mode required" };
    }
    if (guestHearsMixOnly(useDawStore.getState().guestMode) && mode !== "mix") {
      return { status: "disabled", reason: GUESTS_HEAR_FULL_MIX };
    }
    useDawStore.getState().setAuditionMode(mode as AuditionMode);
    return { status: "ok" };
  });

  registerCommand("transport.hearOriginal", (args) => {
    const s = useDawStore.getState();
    if (args.on !== true) {
      if (heldFrom !== null && s.auditionMode === "raw") {
        s.setAuditionMode(heldFrom);
      }
      heldFrom = null;
      return { status: "ok" };
    }
    if (guestHearsMixOnly(s.guestMode)) return { status: "ok" };
    if (heldFrom === null && s.auditionMode !== "raw") {
      heldFrom = s.auditionMode;
      s.setAuditionMode("raw");
    }
    return { status: "ok" };
  });

  registerCommand("presence.follow", (args) => {
    const clientId = typeof args.clientId === "string" ? args.clientId : "";
    if (!clientId) {
      return { status: "disabled", reason: "clientId required" };
    }
    const s = useDawStore.getState();
    if (s.followingClientId === clientId) {
      s.stopFollow("local");
      return { status: "ok" };
    }
    if (episodeTransportBlocked(s)) {
      return { status: "disabled", reason: FOLLOW_ON_RECORD_REASON };
    }
    if (!rosterEntry(s.sessionClients, clientId)) {
      return { status: "disabled", reason: toastCopy("presence.gone") };
    }
    s.startFollow(clientId);
    return { status: "ok" };
  });

  registerCommand("presence.goTo", (args) => {
    const clientId = typeof args.clientId === "string" ? args.clientId : "";
    if (!clientId) {
      return { status: "disabled", reason: "clientId required" };
    }
    const s = useDawStore.getState();
    const client = rosterEntry(s.sessionClients, clientId);
    if (!client) {
      return { status: "disabled", reason: toastCopy("presence.gone") };
    }
    const plan = planGoTo(
      client,
      followCapsOf(s.guestMode, s.shellBreakpoint),
      s.project?.timeline_duration_sec ?? Number.NaN,
      s.stage,
    );
    if (!plan) {
      return {
        status: "disabled",
        reason: "This link cannot open where they are",
      };
    }
    const { apply, sec } = plan;
    if (apply.stage) {
      const before = s.stage;
      markUserStageSwitch();
      s.openStage(apply.stage.stage, {
        section: apply.stage.section,
        sheet: apply.stage.sheet,
      });
      if (useDawStore.getState().stage === before) cancelUserStageSwitch();
    }
    if (apply.editSurface) {
      s.setEditSurface(apply.editSurface);
    }
    if (sec !== null) {
      s.setPlayheadSec(sec);
    }
    return { status: "ok" };
  });

  registerCommand("presence.unfollow", () => {
    useDawStore.getState().stopFollow("local");
    return { status: "ok" };
  });

  registerCommand("comment.resolve", async (args) => {
    const s = useDawStore.getState();
    if (
      !s.project ||
      s.guestMode != null ||
      !canManageProjects(s.projectPath)
    ) {
      return { status: "disabled", reason: "Comment resolve is host-only" };
    }
    const { commentId, resolved, by } = args;
    if (
      typeof commentId !== "string" ||
      !commentId ||
      typeof resolved !== "boolean" ||
      typeof by !== "string" ||
      !by.trim()
    ) {
      return {
        status: "disabled",
        reason: "Invalid comment resolve arguments",
      };
    }
    const comment = s.project.comments?.find((c) => c.id === commentId);
    if (!comment) {
      return { status: "disabled", reason: "Unknown comment" };
    }
    if (resolved && comment.resolved) {
      return { status: "disabled", reason: "Comment is already resolved" };
    }
    try {
      await patchComment(s.projectPath, commentId, { resolved, by });
      return { status: "ok" };
    } catch (e) {
      return { status: "disabled", reason: errorMessage(e) };
    }
  });

  const movePlayhead = (sec: number): ExecuteResult => {
    const s = useDawStore.getState();
    s.setPlayheadSec(sec);
    return { status: "ok" };
  };

  registerCommand("navigation.nudgePlayheadBack", (args, ctx) => {
    const delta = playheadNudgeStepSec(Boolean(args.shift));
    return movePlayhead(Math.max(0, ctx.playheadSec - delta));
  });

  registerCommand("navigation.nudgePlayheadForward", (args, ctx) => {
    const delta = playheadNudgeStepSec(Boolean(args.shift));
    return movePlayhead(
      Math.min(ctx.timelineDurationSec, ctx.playheadSec + delta),
    );
  });

  registerCommand("navigation.goToStart", () => movePlayhead(0));

  registerCommand("navigation.goToEnd", (_args, ctx) => {
    const end = Number.isFinite(ctx.timelineDurationSec)
      ? ctx.timelineDurationSec
      : 0;
    return movePlayhead(Math.max(0, end));
  });
}
