import {
  hostLandRecord,
  jobFailure,
  listHostShares,
  loadHostRecordState,
  startRenderPreview,
  waitForPipelineJob,
} from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import {
  bounceRequestOf,
  EXPORT_RANGE_DEFAULTS,
  readExportRangeChoices,
} from "../edit/exportRange";
import { resolveSelectionRange } from "../edit/rangeSelection";
import {
  FEATURE_SHARE_UI_MENU,
  hasFeature,
  peekCachedFeatures,
} from "../extensions/features";
import {
  activeGuestLink,
  announceRoomToneAsks,
  assertCreateAllowed,
  CreateHeld,
  copyText,
  createdRoomNotes,
  createRecordRoom,
  createRecordRoomAndCopyGuestLink,
  HOST_COMMENT_QUEUE_TOKEN,
  landGate,
  liveTakeOpen,
  MARKER_BODY,
  NO_RECORD_ROOM_REASON,
  postLiveComment,
  recordOrSkipPreRoll,
  sendRecordHostCommand,
  submitHostRecordTransport,
  uncoveredPendingIds,
  useRecordHostStore,
  withLiveKeys,
} from "../record";
import { canManageProjects, canRefreshMix } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { type RoomKeyHandlers, roomKeys } from "../state/roomKeys";
import { seedStudioJob } from "../state/seedStudioJob";
import { isRangeSelection } from "../state/selection";
import { shareUndoOpen, UNDO_STILL_OPEN } from "../state/shareUndoOpen";
import { ApiError, errorMessage } from "../utils/apiError";
import { projectHasSourceAudio } from "../utils/projectMedia";
import { toastCopy } from "../utils/toastCatalog";
import { startBounce } from "./bounceRunnerHandle";
import { type CommandContext, evaluateWhen } from "./context";
import { registerCommand } from "./execute";
import { runRangeAction } from "./rangeActions";
import type { ExecuteResult } from "./types";

const GUIDES_URL = "https://docs.sharecut.studio/";

export function openGuides(): void {
  window.open(GUIDES_URL, "_blank", "noopener,noreferrer");
}

/** Same rule and reason as the `hostProjectLoaded` when-clause (handlers run with skipWhen). */
export function hostProjectGate(ctx: CommandContext): ExecuteResult | null {
  const gate = evaluateWhen("hostProjectLoaded", ctx);
  return gate.ok ? null : { status: "disabled", reason: gate.reason };
}
function stringIds(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((id): id is string => typeof id === "string")
    : [];
}

/** Same rule and reason as the `recordRoomOpen` when-clause (handlers run with skipWhen). */
function recordRoomGate(ctx: CommandContext): ExecuteResult | null {
  const gate = evaluateWhen("recordRoomOpen", ctx);
  return gate.ok ? null : { status: "disabled", reason: gate.reason };
}
/** Share and record rooms live in the collaboration extension; absent until features load says so. */
function shareFeatureGate(what: string): ExecuteResult | null {
  const features = peekCachedFeatures();
  if (features !== null && !hasFeature(features, FEATURE_SHARE_UI_MENU)) {
    return {
      status: "disabled",
      reason: `${what} requires the online extension`,
    };
  }
  return null;
}

/**
 * Keep a failed record command visible. On the Record stage the room's alert
 * slot shows it, so it is not announced again. Elsewhere it is announced and
 * stored for the stage.
 */
function revealRecordFailure(reason: string): boolean {
  const daw = useDawStore.getState();
  if (daw.stage === "record") {
    useRecordHostStore.getState().setTransportError(reason);
    return false;
  }
  daw.announceStatus(reason, { tone: "error" });
  useRecordHostStore.getState().setTransportError(reason);
  return true;
}

/** One error path for every record command: clear, run, reveal a failure. */
async function runRecordCommand(
  run: () => Promise<ExecuteResult>,
): Promise<ExecuteResult> {
  useRecordHostStore.getState().setTransportError(null);
  try {
    return await run();
  } catch (err) {
    const reason = errorMessage(err);
    const told = revealRecordFailure(reason);
    return { status: "disabled", reason, ...(told ? { told: true } : {}) };
  }
}

function runRecordTransportCommand(
  commandType: string,
): Promise<ExecuteResult> {
  return runRecordCommand(async () => {
    await submitHostRecordTransport(commandType);
    return { status: "ok" };
  });
}
export function registerHostCommands(): void {
  registerCommand("render.refreshMix", async (args) => {
    // The automatic rebuild (useAutoRefreshMix) stays quiet unless it fails.
    const quiet = args.auto === true;
    const transcript = args.subject === "transcript";
    const s = useDawStore.getState();
    if (
      !canRefreshMix(s.projectPath, s.guestMode, s.shareCapabilities) ||
      !s.project
    ) {
      return {
        status: "disabled",
        reason: "Refresh mix not allowed",
        outcome: "failed",
      };
    }
    if (!projectHasSourceAudio(s.project)) {
      const nothingToMix = toastCopy("host.nothingToMix");
      if (quiet) {
        return {
          status: "disabled",
          reason: nothingToMix,
          outcome: "failed",
        };
      }
      s.announceStatus(nothingToMix);
      return {
        status: "disabled",
        reason: nothingToMix,
        told: true,
        outcome: "failed",
      };
    }
    if (s.renderPreviewBusy) {
      return {
        status: "disabled",
        reason: "Refresh already running",
        outcome: "busy",
      };
    }
    const projectEpoch = s.projectEpoch;
    const isCurrentProject = () =>
      useDawStore.getState().projectEpoch === projectEpoch;
    s.setRenderPreviewBusy(true, !quiet);
    s.setRenderPreviewOwnJobId(null);
    if (!quiet) {
      s.announceStatus(
        toastCopy(
          transcript ? "host.updatingTranscript" : "host.refreshingMix",
        ),
      );
    }
    try {
      const started = await startRenderPreview(s.projectPath);
      if (!isCurrentProject()) {
        return {
          status: "disabled",
          reason: "Project changed during refresh",
          told: true,
          outcome: "cancelled",
        };
      }
      if (started.mode === "job") {
        useDawStore.getState().setRenderPreviewOwnJobId(started.job.id);
        seedStudioJob(started.job);
        const done = await waitForPipelineJob(started.job.id);
        if (done.status === "cancelled") {
          if (isCurrentProject()) {
            seedStudioJob(done);
            useDawStore.getState().setRenderPreviewCancelledJob(done.id);
          }
          return {
            status: "disabled",
            reason: "Render preview cancelled",
            told: true,
            outcome: "cancelled",
          };
        }
        if (done.status === "error") {
          seedStudioJob(done);
          const reason = jobFailure(done, "Render preview failed").message;
          if (isCurrentProject() && !quiet) {
            useDawStore
              .getState()
              .announceStatus(toastCopy("host.refreshFailed", reason), {
                tone: "error",
              });
          }
          return {
            status: "disabled",
            reason,
            told: true,
            outcome: "failed",
          };
        }
      } else if (started.cancelled) {
        if (isCurrentProject()) {
          useDawStore
            .getState()
            .setRenderPreviewCancelledJob(`cancelled-${Date.now()}`);
        }
        return {
          status: "disabled",
          reason: "Render preview cancelled",
          told: true,
          outcome: "cancelled",
        };
      } else if (!started.ok) {
        const reason = "Render preview failed";
        if (isCurrentProject() && !quiet) {
          useDawStore
            .getState()
            .announceStatus(toastCopy("host.refreshFailed", reason), {
              tone: "error",
            });
        }
        return { status: "disabled", reason, told: true, outcome: "failed" };
      }
      if (!isCurrentProject()) {
        return {
          status: "disabled",
          reason: "Project changed during refresh",
          told: true,
          outcome: "cancelled",
        };
      }
      await refreshDocumentProject(s.projectPath);
      if (!isCurrentProject()) {
        return {
          status: "disabled",
          reason: "Project changed during refresh",
          told: true,
          outcome: "cancelled",
        };
      }
      const store = useDawStore.getState();
      store.setHighlightStaleRender(false);
      if (!quiet) {
        store.announceStatus(
          toastCopy(
            transcript ? "host.transcriptUpdated" : "host.mixRefreshed",
          ),
        );
      }
      return { status: "ok" };
    } catch (err) {
      const reason = errorMessage(err);
      const busy = err instanceof ApiError && err.code === "pipeline_busy";
      if (isCurrentProject() && !quiet) {
        useDawStore
          .getState()
          .announceStatus(toastCopy("host.refreshFailed", reason), {
            tone: "error",
          });
      }
      return {
        status: "disabled",
        reason,
        told: true,
        outcome: busy ? "busy" : isCurrentProject() ? "failed" : "cancelled",
      };
    } finally {
      if (isCurrentProject()) {
        useDawStore.getState().setRenderPreviewBusy(false);
        useDawStore.getState().setHighlightStaleRender(false);
      }
    }
  });

  registerCommand("export.bounce", (_args, ctx) => {
    const blocked = hostProjectGate(ctx);
    if (blocked) {
      return blocked;
    }
    const { project, soloTracks } = useDawStore.getState();
    if (!project) return { status: "disabled", reason: "No project loaded" };
    const made = bounceRequestOf(
      project,
      { intervals: null, trackIds: [] },
      {
        ...EXPORT_RANGE_DEFAULTS,
        formats: readExportRangeChoices().formats,
      },
      soloTracks,
    );
    return made.ok
      ? startBounce(made.request)
      : { status: "disabled", reason: made.reason };
  });

  registerCommand("export.transcript", (_args, ctx) => {
    const blocked = hostProjectGate(ctx);
    if (blocked) {
      return blocked;
    }
    const s = useDawStore.getState();
    s.openStage("deliver", { output: "episode", item: "transcript" });
    return { status: "ok" };
  });

  registerCommand("export.dawSession", (_args, ctx) => {
    const blocked = hostProjectGate(ctx);
    if (blocked) {
      return blocked;
    }
    const s = useDawStore.getState();
    s.openStage("deliver", { output: "episode", item: "daw" });
    return { status: "ok" };
  });

  registerCommand("mcp.connect", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return { status: "disabled", reason: "Connect agent is host-only" };
    }
    s.setHostMcpDialogOpen(true);
    return { status: "ok" };
  });

  registerCommand("help.diagnosticsBundle", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return {
        status: "disabled",
        reason: "Report a problem is host-only",
      };
    }
    s.setHelpDialogOpen(true, "report");
    return { status: "ok" };
  });

  registerCommand("help.guides", () => {
    openGuides();
    return { status: "ok" };
  });

  registerCommand("models.open", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return { status: "disabled", reason: "Manage models is host-only" };
    }
    s.setModelsSheetOpen(true);
    return { status: "ok" };
  });

  registerCommand("segment.library", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return { status: "disabled", reason: "Segment library is host-only" };
    }
    s.setSettingsSheetOpen(false);
    s.setSegmentLibraryOpen(true);
    return { status: "ok" };
  });

  registerCommand("settings.open", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return { status: "disabled", reason: "Settings is host-only" };
    }
    s.setSettingsSheetOpen(true);
    return { status: "ok" };
  });

  registerCommand("storage.open", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return { status: "disabled", reason: "Storage is host-only" };
    }
    if (s.project === null) {
      return { status: "disabled", reason: "Open an episode first" };
    }
    s.setSettingsSheetOpen(false);
    s.setStorageSheetOpen(true);
    return { status: "ok" };
  });

  registerCommand("share.manage", (args, ctx) => {
    const blocked = hostProjectGate(ctx) ?? shareFeatureGate("Invite");
    if (blocked) {
      return blocked;
    }
    const at = args.at;
    useDawStore
      .getState()
      .openInvite(at === "record" || at === "listen" ? at : undefined);
    return { status: "ok" };
  });

  registerCommand("record.createRoom", (args, ctx) => {
    const blocked = hostProjectGate(ctx) ?? shareFeatureGate("Record rooms");
    if (blocked) {
      return blocked;
    }
    if (shareUndoOpen()) {
      return { status: "disabled", reason: UNDO_STILL_OPEN };
    }
    if (useRecordHostStore.getState().snapshot) {
      return {
        status: "disabled",
        reason:
          "A record room is already open. End room in the Record header first.",
      };
    }
    const s = useDawStore.getState();
    return runRecordCommand(async () => {
      try {
        await assertCreateAllowed(s.projectPath, null);
      } catch (err) {
        if (err instanceof CreateHeld) {
          return { status: "disabled", reason: err.message };
        }
        throw err;
      }
      const solo = args.copyLink === false;
      const { copied, room } = solo
        ? await createRecordRoom(s.projectPath)
        : await createRecordRoomAndCopyGuestLink(s.projectPath);
      const snap = await loadHostRecordState(s.projectPath);
      if (snap) {
        useRecordHostStore.getState().setSnapshot(snap);
      }
      const notes = createdRoomNotes(room).join(" ");
      const message = solo
        ? toastCopy("host.recordRoomCreatedSolo", notes || undefined)
        : toastCopy("host.recordRoomCreated", copied, notes || undefined);
      if (notes) {
        s.announceStatus(message, { tone: "error" });
      } else {
        s.announceStatus(message);
      }
      return { status: "ok" };
    });
  });

  registerCommand("record.copyGuestLink", (_args, ctx) => {
    const blocked = recordRoomGate(ctx);
    if (blocked) {
      return blocked;
    }
    const s = useDawStore.getState();
    return runRecordCommand(async () => {
      const snap =
        useRecordHostStore.getState().snapshot ??
        (await loadHostRecordState(s.projectPath));
      if (!snap) {
        return { status: "disabled", reason: NO_RECORD_ROOM_REASON };
      }
      const { shares } = await listHostShares(s.projectPath);
      const url = activeGuestLink(shares, snap.session_id);
      if (!url) {
        throw new Error(
          "This room's guest link is closed. Replace the guest invite in Invite.",
        );
      }
      await copyText(await withLiveKeys(url, snap.session_id));
      s.announceStatus(toastCopy("host.guestLinkCopied"));
      return { status: "ok" };
    });
  });

  registerCommand(
    "record.start",
    (args, ctx) =>
      recordRoomGate(ctx) ??
      runRecordCommand(async () => {
        const without = stringIds(args.without);
        const live = useRecordHostStore.getState().snapshot;
        const daw = useDawStore.getState();
        if (
          live &&
          daw.stage !== "record" &&
          uncoveredPendingIds(live, without).length > 0
        ) {
          daw.openStage("record");
        }
        await recordOrSkipPreRoll({ without });
        return { status: "ok" };
      }),
  );
  registerCommand(
    "record.setPreRoll",
    (args, ctx) =>
      recordRoomGate(ctx) ??
      runRecordCommand(async () => {
        const current =
          useRecordHostStore.getState().snapshot?.pre_roll_enabled !== false;
        await submitHostRecordTransport("SetPreRoll", {
          enabled: typeof args.enabled === "boolean" ? args.enabled : !current,
        });
        return { status: "ok" };
      }),
  );
  registerCommand(
    "record.setGuestsSeeNotes",
    (args, ctx) =>
      recordRoomGate(ctx) ??
      runRecordCommand(async () => {
        const current =
          useRecordHostStore.getState().snapshot?.guests_see_notes === true;
        await submitHostRecordTransport("SetGuestsSeeNotes", {
          enabled: typeof args.enabled === "boolean" ? args.enabled : !current,
        });
        return { status: "ok" };
      }),
  );
  registerCommand(
    "record.roomTone",
    (_args, ctx) =>
      recordRoomGate(ctx) ??
      runRecordCommand(async () => {
        await submitHostRecordTransport("RoomToneCountdown");
        useDawStore
          .getState()
          .announceStatus(toastCopy("host.roomToneStarted"));
        return { status: "ok" };
      }),
  );
  registerCommand("record.setTarget", (args, ctx) => {
    const blocked = recordRoomGate(ctx);
    if (blocked) {
      return blocked;
    }
    if (args.target == null) {
      return {
        status: "disabled",
        reason: "Choose where this session lands on the Record stage.",
      };
    }
    return runRecordCommand(async () => {
      await submitHostRecordTransport("SetTarget", {
        target: args.target,
      });
      return { status: "ok" };
    });
  });
  registerCommand(
    "record.pause",
    (_args, ctx) => recordRoomGate(ctx) ?? runRecordTransportCommand("Pause"),
  );
  registerCommand(
    "record.resume",
    (_args, ctx) => recordRoomGate(ctx) ?? runRecordTransportCommand("Resume"),
  );
  registerCommand(
    "record.stop",
    (_args, ctx) => recordRoomGate(ctx) ?? runRecordTransportCommand("Stop"),
  );
  registerCommand("record.land", (_args, ctx) => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) {
      return { status: "disabled", reason: "Landing recordings is host-only" };
    }
    const blocked = recordRoomGate(ctx);
    if (blocked) {
      return blocked;
    }
    const snap = useRecordHostStore.getState().snapshot;
    const gate = snap ? landGate(snap) : null;
    if (gate && !gate.enabled) {
      return { status: "disabled", reason: gate.reason };
    }
    return runRecordCommand(async () => {
      const result = await hostLandRecord(s.projectPath);
      const n = Array.isArray(result.clips) ? result.clips.length : 0;
      await refreshDocumentProject(s.projectPath);
      useDawStore.getState().announceStatus(toastCopy("host.landedClips", n));
      announceRoomToneAsks(result.room_tone_asks);
      return { status: "ok" };
    });
  });

  registerCommand("record.marker", () => {
    const snap = useRecordHostStore.getState().snapshot;
    if (!snap || !liveTakeOpen(snap.state)) {
      return { status: "disabled", reason: "Record a take to drop a marker" };
    }
    postLiveComment(sendRecordHostCommand, HOST_COMMENT_QUEUE_TOKEN, {
      body: MARKER_BODY,
      takeIndex: snap.take_index,
      recordingMs: snap.recording_ms ?? 0,
      author: "p_host",
    });
    useDawStore.getState().announceStatus(toastCopy("host.marker"));
    return { status: "ok" };
  });

  const roomKey =
    (pick: (k: RoomKeyHandlers) => (() => void) | undefined) =>
    (): ExecuteResult => {
      const k = roomKeys();
      const run = k ? pick(k) : undefined;
      if (!run) return { status: "disabled", reason: "Not available here" };
      run();
      return { status: "ok" };
    };
  registerCommand(
    "room.mute",
    roomKey((k) => k.mute),
  );
  registerCommand(
    "room.take",
    roomKey((k) => k.start),
  );
  registerCommand(
    "room.stop",
    roomKey((k) => k.stop),
  );
  registerCommand(
    "room.pause",
    roomKey((k) => k.pause),
  );

  registerCommand("export.deliverables", (_args, ctx) => {
    const gate = evaluateWhen("canExportDeliverables", ctx);
    if (!gate.ok) {
      return { status: "disabled", reason: gate.reason };
    }
    const s = useDawStore.getState();
    if (!ctx.canManageProjects) {
      s.openStage("deliver", { output: "episode" });
      s.setExportRequested(true);
      return { status: "ok" };
    }
    if (s.stage !== "deliver" && isRangeSelection(s.selection)) {
      const resolved = s.project
        ? resolveSelectionRange(s.project, s.selection)
        : null;
      if (resolved?.targets.length === 1) {
        return runRangeAction("bounce");
      }
      const reason = resolved?.reason ?? "Choose the audible occurrence";
      return { status: "disabled", reason };
    }
    s.openStage("deliver");
    s.setExportRequested(true);
    return { status: "ok" };
  });
}
