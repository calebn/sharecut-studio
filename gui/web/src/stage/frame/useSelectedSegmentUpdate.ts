import { useEffect, useRef, useState } from "react";
import {
  previewSegmentUpdate,
  type SegmentUpdatePreview,
  updateSegment,
} from "../../api";
import { useDawStore } from "../../state/dawStore";
import { selectedClipIdsOf } from "../../state/selection";
import type { HistoryEntryId } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { newCommandId } from "../../utils/documentClient";
import { toastCopy } from "../../utils/toastCatalog";

export type SelectedSegmentUpdate = {
  key: string;
  projectPath: string;
  projectEpoch: number;
  head: HistoryEntryId | null | undefined;
  clipId: string;
  segmentId: string;
  name: string;
  installedVersion: number;
  targetVersion: number;
};

type ReviewState =
  | { kind: "idle" }
  | { kind: "reviewing" }
  | { kind: "reviewed"; preview: SegmentUpdatePreview; commandId: string }
  | { kind: "applying" }
  | { kind: "queued" }
  | { kind: "failed"; detail: string };

function sameCopy(target: SelectedSegmentUpdate): boolean {
  const current = useDawStore.getState();
  const selected = selectedClipIdsOf(current.selection);
  return (
    current.projectPath === target.projectPath &&
    current.projectEpoch === target.projectEpoch &&
    (current.project?.history.edit_head_id ??
      current.project?.history.head_id) === target.head &&
    selected.length === 1 &&
    selected[0] === target.clipId
  );
}

function failure(error: unknown): string {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "segment_update_changed")
    return "The episode or library changed. Review the update again.";
  if (code === "segment_update_unsupported")
    return "This copy does not match the newer version. You can keep the current audio.";
  return "Could not review or update this copy. Review it again before updating.";
}

export function useSelectedSegmentUpdate(target: SelectedSegmentUpdate | null) {
  const key = target?.key ?? null;
  const latest = useRef(key);
  latest.current = key;
  const active = useRef<{ key: string; controller?: AbortController } | null>(
    null,
  );
  const [held, setHeld] = useState<{ key: string; state: ReviewState } | null>(
    null,
  );
  const [scopeKey, setScopeKey] = useState(key);
  if (scopeKey !== key) {
    setScopeKey(key);
    setHeld(null);
  }
  const state: ReviewState =
    scopeKey === key && held?.key === key ? held.state : { kind: "idle" };

  useEffect(() => {
    return () => {
      if (active.current?.key === key) {
        active.current.controller?.abort();
        active.current = null;
      }
    };
  }, [key]);

  useEffect(
    () =>
      useDawStore.subscribe((now, previous) => {
        if (
          now.selection !== previous.selection ||
          now.projectPath !== previous.projectPath ||
          now.projectEpoch !== previous.projectEpoch ||
          now.chrome.segmentLibraryOpen !==
            previous.chrome.segmentLibraryOpen ||
          now.chrome.saveSegmentOpen !== previous.chrome.saveSegmentOpen ||
          (now.project?.history.edit_head_id ??
            now.project?.history.head_id) !==
            (previous.project?.history.edit_head_id ??
              previous.project?.history.head_id)
        ) {
          active.current?.controller?.abort();
          active.current = null;
          setHeld(null);
        }
      }),
    [],
  );

  const review = async () => {
    if (
      !target ||
      active.current ||
      !sameCopy(target) ||
      latest.current !== target.key
    )
      return;
    const request = { key: target.key, controller: new AbortController() };
    active.current = request;
    const current = () =>
      active.current === request &&
      latest.current === target.key &&
      sameCopy(target);
    setHeld({ key: target.key, state: { kind: "reviewing" } });
    try {
      const preview = await previewSegmentUpdate(
        target.projectPath,
        target.clipId,
        target.targetVersion,
        request.controller.signal,
      );
      if (!current()) return;
      if (
        preview.segment_id !== target.segmentId ||
        preview.installed_version !== target.installedVersion
      )
        throw new Error("The selected segment changed during preview.");
      setHeld({
        key: target.key,
        state: { kind: "reviewed", preview, commandId: newCommandId() },
      });
    } catch (error) {
      if (current())
        setHeld({
          key: target.key,
          state: { kind: "failed", detail: failure(error) },
        });
    } finally {
      if (active.current === request) active.current = null;
    }
  };

  const apply = async () => {
    if (
      !target ||
      state.kind !== "reviewed" ||
      active.current ||
      !sameCopy(target) ||
      latest.current !== target.key
    )
      return;
    const request = { key: target.key };
    active.current = request;
    const { preview, commandId } = state;
    setHeld({ key: target.key, state: { kind: "applying" } });
    try {
      const result = await updateSegment(target.projectPath, preview, {
        command_id: commandId,
        refusalInline: true,
      });
      const now = useDawStore.getState();
      if (
        now.projectPath !== target.projectPath ||
        now.projectEpoch !== target.projectEpoch
      )
        return;
      if (result.queued) {
        if (latest.current === target.key)
          setHeld({ key: target.key, state: { kind: "queued" } });
        now.announceStatus(toastCopy("segment.updateQueued"));
      } else {
        now.announceStatus(
          toastCopy("segment.updated", target.name),
          result.historyHead ? { undo: result.historyHead } : undefined,
        );
        if (latest.current === target.key)
          setHeld({ key: target.key, state: { kind: "idle" } });
      }
    } catch (error) {
      if (
        active.current === request &&
        latest.current === target.key &&
        sameCopy(target)
      )
        setHeld({
          key: target.key,
          state: { kind: "failed", detail: failure(error) },
        });
    } finally {
      if (active.current === request) active.current = null;
    }
  };

  return { state, review, apply };
}
