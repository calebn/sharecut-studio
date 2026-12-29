import {
  addTrackCommand,
  closeEpisodeProject,
  openEpisodeProject,
  pickEpisodeProject,
  removeTrackCommand,
  reorderTrackCommand,
  replyHistoryHead,
} from "../api";
import { desktopCloseGuardArmed } from "../desktop/useDesktopCloseGuard";
import { redisplayDrafts } from "../document/applyDocumentUpdate";
import { currentDocumentSeq } from "../document/cursor";
import { revertOptimisticIfUnchanged } from "../document/optimisticRevert";
import { canIngestMedia, isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { selectedTrackIdsOf } from "../state/selection";
import { withAbortTimeout } from "../utils/abortTimeout";
import { errorMessage, openPathFailure } from "../utils/apiError";
import { trackHasAudioContent } from "../utils/projectMedia";
import { homeUrl, projectUrl } from "../utils/projectUrl";
import { toastCopy } from "../utils/toastCatalog";
import { saveLivePinBeforeLeaving } from "../video/leavingProgram";
import { registerCommand } from "./execute";
import { enqueueTrackMutate } from "./trackMutation";
import type { ExecuteResult } from "./types";

const PROJECT_SWITCH_BLOCKED = toastCopy("project.switchBlocked");
export const REMOVE_ONE_TRACK = "Select one track to remove";

let projectOpenInFlight = false;
let inFlightProjectOpenPath: string | null = null;
let queuedProjectOpenPath: string | null = null;
let projectNewInFlight = false;
/** Studio New stops waiting for the unpin after this long and stays open. */
export const PROJECT_CLOSE_TIMEOUT_MS = 10_000;
/** If the page is still here this long after navigating Home (a leave-page prompt answered Stay), New works again. */
export const PROJECT_NEW_RETRY_MS = 5_000;
export function _resetProjectOpenInFlightForTests(): void {
  projectOpenInFlight = false;
  inFlightProjectOpenPath = null;
  queuedProjectOpenPath = null;
  projectNewInFlight = false;
}
function resolveInspectorTrackId(args: Record<string, unknown>): string | null {
  if (typeof args.trackId === "string" && args.trackId) {
    return args.trackId;
  }
  const s = useDawStore.getState();
  return s.selection?.kind === "track" ? s.selection.trackId : null;
}

function moveSelectedTrack(
  args: Record<string, unknown>,
  direction: -1 | 1,
): Promise<ExecuteResult> {
  const invoked = useDawStore.getState();
  const trackId =
    invoked.selection?.kind === "track" ? invoked.selection.trackId : null;
  const projectPath = invoked.projectPath;
  return enqueueTrackMutate(async () => {
    const s = useDawStore.getState();
    if (
      !trackId ||
      s.selection?.kind !== "track" ||
      s.selection.trackId !== trackId ||
      s.projectPath !== projectPath ||
      (args.trackId !== undefined && args.trackId !== trackId) ||
      !s.project
    ) {
      return { status: "disabled", reason: "Track selection changed" };
    }
    const current = s.project.tracks.findIndex((t) => t.id === trackId);
    const next = current + direction;
    if (current < 0 || next < 0 || next >= s.project.tracks.length) {
      return {
        status: "disabled",
        reason: direction < 0 ? "Already at top" : "Already at bottom",
      };
    }
    return applyTrackReorder(trackId, next);
  });
}
async function applyTrackReorder(
  trackId: string,
  index: number,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canIngestMedia(s.projectPath, s.guestMode, s.shareCapabilities)) {
    return { status: "disabled", reason: "Media ingest not allowed" };
  }
  if (!Number.isFinite(index) || !Number.isInteger(index)) {
    return { status: "disabled", reason: "index must be an integer" };
  }
  const previous = s.projectEditBasis();
  if (!previous?.tracks.some((t) => t.id === trackId)) {
    return { status: "disabled", reason: "Unknown track" };
  }
  const seqAtStart = currentDocumentSeq();
  // The command begins its draft before it first awaits, so showing the drafts
  // now shows the new order at once.
  const sending = reorderTrackCommand(s.projectPath, trackId, index);
  redisplayDrafts();
  const optimistic = useDawStore.getState().project;
  try {
    const reply = await sending;
    useDawStore.getState().announceStatus(toastCopy("project.trackReordered"), {
      undo: replyHistoryHead(reply),
    });
    return { status: "ok" };
  } catch (e) {
    if (optimistic)
      revertOptimisticIfUnchanged(
        previous,
        seqAtStart,
        s.projectPath,
        optimistic,
      );
    const msg = errorMessage(e);
    useDawStore
      .getState()
      .announceStatus(toastCopy("action.failed", "Reorder", msg), {
        tone: "error",
      });
    return { status: "disabled", reason: msg, told: true };
  }
}
function closeProjectAndGoHome(failure: string): ExecuteResult {
  if (desktopCloseGuardArmed()) {
    useDawStore
      .getState()
      .announceStatus(PROJECT_SWITCH_BLOCKED, { tone: "error" });
    return { status: "disabled", reason: PROJECT_SWITCH_BLOCKED, told: true };
  }
  if (projectNewInFlight) {
    return { status: "ok" };
  }
  projectNewInFlight = true;
  useDawStore.getState().announceStatus(toastCopy("project.closing"));
  const projectPath = useDawStore.getState().projectPath;
  void (async () => {
    await saveLivePinBeforeLeaving();
    try {
      await withAbortTimeout(
        PROJECT_CLOSE_TIMEOUT_MS,
        "Closing the project timed out",
        closeEpisodeProject,
      );
    } catch (e) {
      // Home would show while host MCP stays pinned; stay and say so.
      projectNewInFlight = false;
      useDawStore
        .getState()
        .announceStatus(toastCopy("action.failed", failure, errorMessage(e)), {
          tone: "error",
        });
      // A timed-out close may still land on the server; re-pin what Studio shows.
      if (
        e instanceof DOMException &&
        e.name === "TimeoutError" &&
        projectPath &&
        !isShareProjectKey(projectPath)
      ) {
        void openEpisodeProject(projectPath).catch(() => undefined);
      }
      return;
    }
    window.location.assign(homeUrl(window.location.href));
    setTimeout(() => {
      projectNewInFlight = false;
    }, PROJECT_NEW_RETRY_MS);
  })();
  return { status: "ok" };
}

function takeQueuedProjectOpen(): string | null {
  const next = queuedProjectOpenPath;
  queuedProjectOpenPath = null;
  return next;
}

async function restoreServerPin(displayedProjectPath: string): Promise<void> {
  if (displayedProjectPath && !isShareProjectKey(displayedProjectPath)) {
    try {
      await openEpisodeProject(displayedProjectPath);
    } catch {
      // Best-effort re-pin of the displayed episode after a superseded open moved the server pin.
    }
  } else if (!displayedProjectPath) {
    try {
      await closeEpisodeProject();
    } catch {
      // Best-effort unpin when no episode is displayed.
    }
  }
}

type OpenTargetOutcome =
  { kind: "path"; path: string } | { kind: "navigated" } | { kind: "done" };

async function resolveOpenTarget(given: string): Promise<OpenTargetOutcome> {
  if (given) {
    return { kind: "path", path: given };
  }
  let picked: Awaited<ReturnType<typeof pickEpisodeProject>>;
  try {
    picked = await pickEpisodeProject();
  } catch (err) {
    if (queuedProjectOpenPath === null) {
      const reason = openPathFailure(err) ?? errorMessage(err);
      useDawStore
        .getState()
        .announceStatus(toastCopy("project.openFailed", reason), {
          tone: "error",
        });
    }
    return { kind: "done" };
  }
  if (queuedProjectOpenPath !== null) {
    return { kind: "done" };
  }
  if ("cancelled" in picked && picked.cancelled) {
    if (picked.detail) {
      useDawStore.getState().announceStatus(picked.detail);
    }
    return { kind: "done" };
  }
  if ("unavailable" in picked && picked.unavailable) {
    // No OS folder picker here: Home's Open other asks for the folder in a path field.
    await saveLivePinBeforeLeaving();
    window.location.assign(homeUrl(window.location.href, { openOther: true }));
    return { kind: "navigated" };
  }
  if ("project_path" in picked && picked.project_path.trim()) {
    return { kind: "path", path: picked.project_path.trim() };
  }
  return { kind: "done" };
}

async function drainProjectOpens(initialGiven: string): Promise<void> {
  let currentGiven: string | null = initialGiven;
  let serverPinMoved = false;
  let navigated = false;
  try {
    while (currentGiven !== null) {
      inFlightProjectOpenPath = currentGiven || null;
      const target = await resolveOpenTarget(currentGiven);
      if (target.kind === "navigated") {
        navigated = true;
        break;
      }
      if (target.kind !== "path") {
        currentGiven = takeQueuedProjectOpen();
        continue;
      }
      inFlightProjectOpenPath = target.path;
      if (desktopCloseGuardArmed()) {
        queuedProjectOpenPath = null;
        useDawStore
          .getState()
          .announceStatus(PROJECT_SWITCH_BLOCKED, { tone: "error" });
        break;
      }
      if (target.path !== useDawStore.getState().projectPath) {
        await saveLivePinBeforeLeaving();
      }
      try {
        const out = await openEpisodeProject(target.path);
        const displayedPath = useDawStore.getState().projectPath;
        serverPinMoved = out.project_path !== displayedPath;
        if (queuedProjectOpenPath !== null) {
          currentGiven = takeQueuedProjectOpen();
          continue;
        }
        if (desktopCloseGuardArmed()) {
          useDawStore
            .getState()
            .announceStatus(PROJECT_SWITCH_BLOCKED, { tone: "error" });
          break;
        }
        // The engine resolves the path; the file may already be the open project.
        if (out.project_path === displayedPath) {
          useDawStore
            .getState()
            .announceStatus(toastCopy("project.alreadyOpen"));
          currentGiven = takeQueuedProjectOpen();
          continue;
        }
        window.location.assign(
          projectUrl(window.location.href, out.project_path),
        );
        navigated = true;
        break;
      } catch (err) {
        if (queuedProjectOpenPath === null) {
          const reason = openPathFailure(err) ?? errorMessage(err);
          useDawStore
            .getState()
            .announceStatus(toastCopy("project.openFailed", reason), {
              tone: "error",
            });
        }
        currentGiven = takeQueuedProjectOpen();
      }
    }
    if (!navigated && serverPinMoved) {
      inFlightProjectOpenPath = null;
      await restoreServerPin(useDawStore.getState().projectPath);
    }
  } finally {
    projectOpenInFlight = false;
    inFlightProjectOpenPath = null;
    const next = takeQueuedProjectOpen();
    if (next !== null) {
      runProjectOpen(next);
    }
  }
}

function runProjectOpen(given: string): ExecuteResult {
  if (desktopCloseGuardArmed()) {
    useDawStore
      .getState()
      .announceStatus(PROJECT_SWITCH_BLOCKED, { tone: "error" });
    return { status: "disabled", reason: PROJECT_SWITCH_BLOCKED, told: true };
  }
  if (projectOpenInFlight) {
    if (given) {
      queuedProjectOpenPath = given === inFlightProjectOpenPath ? null : given;
    }
    return { status: "ok" };
  }
  if (given && useDawStore.getState().projectPath === given) {
    useDawStore.getState().announceStatus(toastCopy("project.alreadyOpen"));
    return { status: "ok" };
  }
  projectOpenInFlight = true;
  inFlightProjectOpenPath = given || null;
  void drainProjectOpens(given);
  return { status: "ok" };
}

export function registerProjectMediaCommands(): void {
  registerCommand("project.new", () => closeProjectAndGoHome("New project"));

  registerCommand("project.home", () =>
    closeProjectAndGoHome("Closing the project"),
  );

  registerCommand("project.open", (args) => {
    // `path` (the palette's Projects group) skips the picker and opens that episode.
    const given = typeof args.path === "string" ? args.path.trim() : "";
    return runProjectOpen(given);
  });

  registerCommand("track.add", async () => {
    const s = useDawStore.getState();
    if (!canIngestMedia(s.projectPath, s.guestMode, s.shareCapabilities)) {
      return { status: "disabled", reason: "Media ingest not allowed" };
    }
    await addTrackCommand(s.projectPath, {});
    return { status: "ok" };
  });

  registerCommand("track.remove", async (args) => {
    const asked = useDawStore.getState();
    if (
      !canIngestMedia(
        asked.projectPath,
        asked.guestMode,
        asked.shareCapabilities,
      )
    ) {
      return { status: "disabled", reason: "Media ingest not allowed" };
    }
    const trackId = resolveInspectorTrackId(args);
    if (!trackId) {
      return { status: "disabled", reason: "No track selected in inspector" };
    }
    if (
      typeof args.trackId !== "string" &&
      selectedTrackIdsOf(asked.selection).length > 1
    ) {
      return { status: "disabled", reason: REMOVE_ONE_TRACK };
    }
    const label =
      asked.project?.tracks.find((t) => t.id === trackId)?.label || trackId;
    return enqueueTrackMutate(async () => {
      const s = useDawStore.getState();
      if (
        s.projectPath !== asked.projectPath ||
        !s.project?.tracks.some((t) => t.id === trackId)
      ) {
        return { status: "disabled", reason: "Unknown track" };
      }
      try {
        const reply = await removeTrackCommand(s.projectPath, trackId);
        useDawStore
          .getState()
          .announceStatus(toastCopy("project.trackRemoved", label), {
            undo: replyHistoryHead(reply),
            kind: "delete",
          });
        const next = useDawStore.getState();
        next.setSelection(null, null);
        return { status: "ok" };
      } catch (e) {
        const msg = errorMessage(e);
        useDawStore
          .getState()
          .announceStatus(toastCopy("action.failed", "Remove", msg), {
            tone: "error",
          });
        return { status: "disabled", reason: msg, told: true };
      }
    });
  });

  registerCommand("track.reorder", async (args) => {
    return enqueueTrackMutate(async () => {
      const trackId = resolveInspectorTrackId(args);
      if (!trackId) {
        return { status: "disabled", reason: "No track selected in inspector" };
      }
      return applyTrackReorder(trackId, Number(args.index));
    });
  });

  registerCommand("track.moveUp", async (args) => {
    return moveSelectedTrack(args, -1);
  });

  registerCommand("track.moveDown", async (args) => {
    return moveSelectedTrack(args, 1);
  });

  registerCommand("media.import", async (args) => {
    const s = useDawStore.getState();
    if (!canIngestMedia(s.projectPath, s.guestMode, s.shareCapabilities)) {
      return { status: "disabled", reason: "Media ingest not allowed" };
    }
    const { awaitsAudio, ingestFiles, pickAudioFiles } = await import(
      "../ingest/ingestFiles"
    );
    const files = await pickAudioFiles(typeof args.trackId !== "string");
    if (!files.length) {
      return { status: "disabled", reason: "No files selected" };
    }
    // Import never swaps a recording for another. Only a caller that names the track does.
    const { project, selection } = useDawStore.getState();
    const empty = project?.tracks.find(
      (track) =>
        selection?.kind === "track" &&
        track.id === selection.trackId &&
        !trackHasAudioContent(track, project) &&
        !awaitsAudio(s.projectPath, track.id),
    );
    const trackId =
      typeof args.trackId === "string" ? args.trackId : (empty?.id ?? null);
    await ingestFiles(
      files,
      trackId ? { kind: "track", id: trackId } : { kind: "new" },
    );
    return { status: "ok" };
  });
}
