import {
  deleteSnapshot,
  loadHistoryPreview,
  renameSnapshot,
  type SavedSnapshotReply,
  saveSnapshot,
  undeleteSnapshot,
} from "../api";
import {
  documentScope,
  isCurrentDocumentScope,
} from "../document/authorityState";
import { submitHistoryRestore } from "../services/historyRestore";
import { useDawStore } from "../state/dawStore";
import {
  editSavesInFlight,
  headLandedSince,
  savesLandedMark,
} from "../state/documentSendOrder";
import type { HistoryPreviewState } from "../state/historyPreviewSlice";
import {
  type HistoryEntryId,
  type HistoryTarget,
  parseHistoryEntryId,
} from "../types/project";
import {
  ApiError,
  errorMessage,
  HISTORY_REFUSAL_CODES,
  HISTORY_STALE_CODE,
} from "../utils/apiError";
import { relativeTime } from "../utils/relativeTime";
import { toastCopy } from "../utils/toastCatalog";
import { registerCommand } from "./execute";
import { historyRestoreRefusal } from "./historyAvailability";
import { knownHead } from "./historyHead";
import { notifyHistoryWentBack } from "./historyUndoneHost";
import { flushPendingMix } from "./trackMix";
import type { ExecuteResult } from "./types";

const NOT_VIEWING: ExecuteResult = {
  status: "disabled",
  reason: "Press a step in History to view it first",
};

export const GOING_BACK_REASON = "Going back…";
export const LOADING_POINT_REASON = "Loading that point…";
export const UPDATING_POINT_REASON = "Updating what's different…";

type HistoryPreviewRequest = {
  target: HistoryTarget;
  rowKey: string;
  label: string;
  at: string | null;
};

const flow: {
  goingBack: boolean;
  unwatch: (() => void) | null;
  refreshingFor: HistoryEntryId | null;
} = { goingBack: false, unwatch: null, refreshingFor: null };

export function isGoingBack(): boolean {
  return flow.goingBack;
}

function refusal(reason: string): ExecuteResult {
  useDawStore.getState().announceStatus(reason, { tone: "error" });
  return { status: "disabled", reason, told: true };
}

function offline(): boolean {
  return typeof navigator !== "undefined" && navigator.onLine === false;
}

function samePoint(a: HistoryPreviewState, b: HistoryPreviewState): boolean {
  return (
    a.rowKey === b.rowKey &&
    a.target.entryId === b.target.entryId &&
    a.target.snapshotId === b.target.snapshotId
  );
}

function shownHead(): HistoryEntryId | null {
  const s = useDawStore.getState();
  return (s.historyPreviewLive ?? s.project)?.history.head_id ?? null;
}

function previewRequest(
  args: Record<string, unknown>,
): HistoryPreviewRequest | null {
  const snapshot = useDawStore
    .getState()
    .project?.history.snapshots?.find((s) => s.id === args.snapshotId);
  const entryId = parseHistoryEntryId(args.entryId);
  const text = (value: unknown, fallback: string | null) =>
    typeof value === "string" ? value : fallback;
  if (snapshot) {
    return {
      target: { snapshotId: snapshot.id },
      rowKey: text(args.rowKey, `snapshot:${snapshot.id}`) ?? "",
      label: text(args.label, snapshot.name) ?? snapshot.name,
      at: text(args.at, snapshot.created_at),
    };
  }
  if (entryId === null) return null;
  return {
    target: { entryId },
    rowKey: text(args.rowKey, `entry:${entryId}`) ?? "",
    label: text(args.label, "") ?? "",
    at: text(args.at, null),
  };
}

async function refreshPreview(
  projectPath: string,
  seen: HistoryPreviewState,
  head: HistoryEntryId,
): Promise<void> {
  flow.refreshingFor = head;
  const landedAtOpen = savesLandedMark(projectPath);
  const settle = (patch: Pick<HistoryPreviewState, "data" | "error">) => {
    const now = useDawStore.getState().historyPreview;
    if (now === null || !samePoint(now, seen)) return;
    useDawStore
      .getState()
      .setHistoryPreview({ ...now, ...patch, headAtOpen: head, landedAtOpen });
  };
  try {
    settle({
      data: await loadHistoryPreview(projectPath, seen.target),
      error: null,
    });
  } catch (error) {
    settle({
      data: null,
      error: errorMessage(error, "Could not load that point"),
    });
  } finally {
    if (flow.refreshingFor === head) flow.refreshingFor = null;
  }
}

function watchHead(projectPath: string): void {
  flow.unwatch?.();
  flow.unwatch = useDawStore.subscribe((state) => {
    const preview = state.historyPreview;
    if (preview === null || state.projectPath !== projectPath) {
      flow.unwatch?.();
      flow.unwatch = null;
      return;
    }
    const head = shownHead();
    if (
      head === null ||
      head === preview.headAtOpen ||
      preview.data === null ||
      flow.refreshingFor === head
    )
      return;
    void refreshPreview(projectPath, preview, head);
  });
}

export async function openHistoryPreview(
  projectPath: string,
  request: HistoryPreviewRequest,
): Promise<ExecuteResult> {
  const daw = useDawStore.getState();
  const refused = historyRestoreRefusal(daw);
  if (refused !== null) return { status: "disabled", reason: refused };
  const head = knownHead(projectPath);
  if (!head) return { status: "disabled", reason: "Open a project first." };
  if (daw.isPlaying) daw.setIsPlaying(false);
  const opened: HistoryPreviewState = {
    ...request,
    headAtOpen: head,
    landedAtOpen: savesLandedMark(projectPath),
    data: null,
    error: null,
  };
  daw.setHistoryPreview(opened);
  if (daw.shellBreakpoint === "phone" && daw.openSheet === "history") {
    daw.setOpenSheet(null);
  }
  const age = request.at ? relativeTime(request.at, new Date()) : "";
  daw.announceStatus(toastCopy("history.viewing", request.label, age), {
    toast: false,
  });
  watchHead(projectPath);
  try {
    const data = await loadHistoryPreview(projectPath, request.target);
    const now = useDawStore.getState();
    if (now.historyPreview === opened) {
      now.setHistoryPreview({ ...opened, data });
    }
  } catch (error) {
    const now = useDawStore.getState();
    if (now.historyPreview === opened) {
      now.setHistoryPreview({
        ...opened,
        error: errorMessage(error, "Could not load that point"),
      });
    }
  }
  return { status: "ok" };
}

export function returnToNow(): ExecuteResult {
  const daw = useDawStore.getState();
  if (daw.historyPreview === null) return NOT_VIEWING;
  daw.setHistoryPreview(null);
  daw.announceStatus(toastCopy("history.backToNow"), { toast: false });
  return { status: "ok" };
}

export function goBackReason(
  preview: HistoryPreviewState,
  liveHead: HistoryEntryId | null,
): string | undefined {
  if (flow.goingBack) return GOING_BACK_REASON;
  if (preview.data === null) return preview.error ?? LOADING_POINT_REASON;
  if (liveHead !== null && liveHead !== preview.headAtOpen) {
    return UPDATING_POINT_REASON;
  }
  return preview.data.already_here
    ? "The project already matches this point."
    : undefined;
}

export async function goBack(projectPath: string): Promise<ExecuteResult> {
  const preview = useDawStore.getState().historyPreview;
  if (preview === null) return NOT_VIEWING;
  if (flow.goingBack) return { status: "disabled", reason: GOING_BACK_REASON };
  const refused = historyRestoreRefusal(useDawStore.getState());
  if (refused !== null) return { status: "disabled", reason: refused };
  if (preview.data === null) {
    return {
      status: "disabled",
      reason: preview.error ?? LOADING_POINT_REASON,
    };
  }
  if (offline()) return refusal(toastCopy("history.goBackOffline"));
  flow.goingBack = true;
  try {
    const scope = documentScope();
    await editSavesInFlight(projectPath);
    await flushPendingMix();
    const now = useDawStore.getState().historyPreview;
    if (
      !isCurrentDocumentScope(scope) ||
      now === null ||
      !samePoint(now, preview)
    ) {
      return refusal(toastCopy("history.goBackStale"));
    }
    if (now.data === null) {
      return { status: "disabled", reason: now.error ?? LOADING_POINT_REASON };
    }
    const expectedHeadId =
      headLandedSince(projectPath, now.landedAtOpen, scope) ?? now.headAtOpen;
    const historyBefore = useDawStore.getState().project?.history ?? null;
    let head: HistoryEntryId | null;
    try {
      head = await submitHistoryRestore(
        projectPath,
        now.target,
        expectedHeadId,
        scope,
      );
    } catch (error) {
      if (error instanceof ApiError && HISTORY_REFUSAL_CODES.has(error.code)) {
        return refusal(
          error.code === HISTORY_STALE_CODE
            ? toastCopy("history.goBackStale")
            : error.message,
        );
      }
      throw error;
    }
    const daw = useDawStore.getState();
    daw.setHistoryPreview(null);
    daw.clearLandedCut();
    daw.announceStatus(toastCopy("history.wentBack", now.label), {
      undo: head,
    });
    const targetEntryId = parseHistoryEntryId(now.data.entry_id);
    if (head !== null && targetEntryId !== null) {
      notifyHistoryWentBack(projectPath, {
        targetEntryId,
        fromHead: expectedHeadId,
        newHead: head,
        label: now.label,
        history: historyBefore,
      });
    }
    return { status: "ok" };
  } finally {
    flow.goingBack = false;
  }
}

export function saveSnapshotRefusal(): string | null {
  const daw = useDawStore.getState();
  const refused = historyRestoreRefusal(daw);
  if (refused !== null) return refused;
  const viewing = daw.historyPreview;
  if (viewing?.target.snapshotId !== undefined) {
    return toastCopy("history.snapshotAlreadySaved", viewing.label);
  }
  return null;
}

async function snapshotCall<T>(
  call: () => Promise<T>,
): Promise<{ ok: true; value: T } | { ok: false; result: ExecuteResult }> {
  if (offline()) {
    return { ok: false, result: refusal(toastCopy("history.snapshotOffline")) };
  }
  try {
    return { ok: true, value: await call() };
  } catch (error) {
    if (error instanceof ApiError && HISTORY_REFUSAL_CODES.has(error.code)) {
      return { ok: false, result: refusal(error.message) };
    }
    throw error;
  }
}

export async function saveSnapshotNamed(
  projectPath: string,
  name: string,
): Promise<ExecuteResult> {
  const refused = saveSnapshotRefusal();
  if (refused !== null) return refusal(refused);
  const entryId = useDawStore.getState().historyPreview?.target.entryId;
  const saved = await snapshotCall<SavedSnapshotReply>(() =>
    saveSnapshot(projectPath, name, entryId),
  );
  if (!saved.ok) return saved.result;
  const { id, name: savedName } = saved.value;
  useDawStore
    .getState()
    .announceStatus(toastCopy("history.snapshotSaved", savedName), {
      reverse: {
        run: async () => {
          await deleteSnapshot(projectPath, id);
          return true;
        },
        done: toastCopy("history.snapshotRemoved", savedName),
      },
    });
  return { status: "ok" };
}

export async function renameSnapshotNamed(
  projectPath: string,
  snapshotId: string,
  name: string,
): Promise<ExecuteResult> {
  const refused = historyRestoreRefusal(useDawStore.getState());
  if (refused !== null) return refusal(refused);
  const renamed = await snapshotCall(() =>
    renameSnapshot(projectPath, snapshotId, name),
  );
  return renamed.ok ? { status: "ok" } : renamed.result;
}

export async function removeSnapshot(
  projectPath: string,
  snapshotId: string,
  name: string,
): Promise<void> {
  const removed = await snapshotCall(() =>
    deleteSnapshot(projectPath, snapshotId),
  );
  if (!removed.ok) return;
  const daw = useDawStore.getState();
  if (daw.historyPreview?.target.snapshotId === snapshotId) {
    daw.setHistoryPreview(null);
  }
  daw.announceStatus(toastCopy("history.snapshotDeleted", name), {
    reverse: {
      run: async () => {
        await undeleteSnapshot(projectPath, snapshotId);
        return true;
      },
      done: toastCopy("history.snapshotBack", name),
    },
  });
}

export function _resetHistoryRestoreForTests(): void {
  flow.unwatch?.();
  flow.goingBack = false;
  flow.unwatch = null;
  flow.refreshingFor = null;
}

export function registerHistoryRestoreCommands(): void {
  registerCommand("history.preview", (args, ctx) => {
    const request = previewRequest(args);
    return request === null
      ? { status: "disabled", reason: "That point is no longer in History." }
      : openHistoryPreview(ctx.projectPath, request);
  });
  registerCommand("history.goBack", (_args, ctx) => goBack(ctx.projectPath));
  registerCommand("history.returnToNow", () => returnToNow());
  registerCommand("history.saveSnapshot", async (args, ctx) => {
    if (typeof args.name === "string") {
      return saveSnapshotNamed(ctx.projectPath, args.name);
    }
    const refused = saveSnapshotRefusal();
    if (refused !== null) return { status: "disabled", reason: refused };
    const daw = useDawStore.getState();
    daw.openStage("edit", { sheet: "history" });
    daw.requestSnapshotForm();
    return { status: "ok" };
  });
}
