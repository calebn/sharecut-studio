import { useEffect, useRef, useState } from "react";
import { currentDocumentSeq } from "../document/cursor";
import { type OverlayTimesBase, overlayTimesBase } from "../document/timesHead";
import { useDawStore } from "../state/dawStore";
import type { ClipDrag, ClipGrip, ClipHandle } from "../system/Clip";
import { TIME_EPS_SEC } from "../types/limits.generated";
import type {
  ProgramOverlayView,
  ProgramView,
} from "../types/project.generated";
import { useStableCallback } from "../utils/useStableCallback";
import { overlayCommandAt } from "../video/overlayCommands";
import { editOverlay } from "../video/overlayEdits";
import type { VideoEditReply } from "../video/videoEdits";
import {
  draggedOverlay,
  overlayAfter,
  overlayDragCommand,
  sharingRow,
} from "./overlayGeometry";
import { selectOnTimeline } from "./selectOnTimeline";
import { snapActive, uniqueTicks } from "./snapOverlay";

/** How long a saved overlay waits for the project to show it, when the reply doesn't say. */
const CATCH_UP_MS = 2000;

/** A drag or a held arrow key: the overlay before it, and where it is now. */
type Gesture = {
  readonly by: "drag" | "keys";
  readonly grip: ClipGrip;
  readonly origin: ProgramOverlayView;
  readonly now: ProgramOverlayView;
  /** The step of History (plus any pending trim steps) that the times of `origin` are of, and so those of `now`. */
  readonly head: OverlayTimesBase;
  /** The overlay in the project when it began, or as the edit it began from left it there. */
  readonly saved: ProgramOverlayView;
  /** How many edits of the overlay had failed when it began. */
  readonly failures: number;
};

/** An overlay as an edit on its way leaves it. */
type Pending = {
  readonly result: ProgramOverlayView;
  readonly head: OverlayTimesBase;
  readonly answer: VideoEditReply | null;
};

/** Whether the two have the same times, but for what the host and the app round differently. */
const sameSpan = (a: ProgramOverlayView, b: ProgramOverlayView) =>
  Math.abs(a.start - b.start) < TIME_EPS_SEC &&
  Math.abs(a.end - b.end) < TIME_EPS_SEC;

/** The overlay at the times of an edit of it, if there is one. */
const withTimes = (
  overlay: ProgramOverlayView,
  edited: ProgramOverlayView | undefined,
): ProgramOverlayView =>
  edited
    ? {
        ...overlay,
        start: edited.start,
        end: edited.end,
        source_start: edited.source_start,
      }
    : overlay;

/** Every time an edge can snap to: the playhead, the camera switches and the other overlays. */
function snapTicksFor(
  program: ProgramView,
  overlays: readonly ProgramOverlayView[],
  id: string,
): readonly number[] {
  return uniqueTicks([
    0,
    useDawStore.getState().playheadSec,
    ...program.shots.flatMap(({ start, end }) => [start, end]),
    ...overlays
      .filter((overlay) => overlay.id !== id)
      .flatMap(({ start, end }) => [start, end]),
  ]);
}

/**
 * Moves and trims overlays, one command for each gesture. An overlay stands where the last
 * gesture left it until the project has the host's answer, which can be elsewhere when someone
 * cut the show, and the next gesture starts from there.
 */
export function useOverlayDrag(
  projectPath: string,
  program: ProgramView,
  pxPerSec: number,
  endSec: number,
) {
  const { overlays } = program;
  // Refs too: a key can come before the render of the one before it.
  const [gesture, setGesture] = useState<Gesture | null>(null);
  const gestureRef = useRef(gesture);
  const [pending, setPending] = useState<ReadonlyMap<string, Pending>>(
    new Map(),
  );
  const pendingRef = useRef(pending);
  const holdGesture = (next: Gesture | null) => {
    gestureRef.current = next;
    setGesture(next);
  };
  const putPending = (id: string, next: Pending | null) => {
    const all = new Map(pendingRef.current);
    if (next) all.set(id, next);
    else all.delete(id);
    pendingRef.current = all;
    setPending(all);
  };
  /** Edits go to the host one after the other. */
  const sending = useRef<Promise<unknown>>(Promise.resolve());
  /** Goes up when an edit of the overlay fails, which drops the ones made on top of it. */
  const failures = useRef(new Map<string, number>());
  const failuresOf = (id: string) => failures.current.get(id) ?? 0;
  /** The last gesture was a drag: the click that ends it is no second press. */
  const dragged = useRef(false);
  /** The overlays where the edits so far leave them. */
  const placed = (edits: ReadonlyMap<string, Pending>) =>
    overlays.map((overlay) =>
      withTimes(overlay, edits.get(overlay.id)?.result),
    );

  useEffect(() => {
    for (const [id, edit] of pending) {
      if (pendingRef.current.get(id) !== edit) continue;
      const { result, answer } = edit;
      if (!answer) continue;
      const now = overlays.find((overlay) => overlay.id === id);
      const isIn = answer.seq !== null && currentDocumentSeq() >= answer.seq;
      if (now && !isIn && !sameSpan(now, result)) continue;
      putPending(id, null);
      const made = gestureRef.current;
      if (now && made?.origin.id === id) holdGesture({ ...made, saved: now });
    }
  });

  const begin = (
    by: Gesture["by"],
    id: string,
    grip: ClipGrip,
  ): Gesture | null => {
    const saved = overlays.find((overlay) => overlay.id === id);
    if (!saved) return null;
    const before = pendingRef.current.get(id);
    const origin = before?.result ?? saved;
    const next = {
      by,
      grip,
      origin,
      now: origin,
      head: before ? before.head : overlayTimesBase(),
      saved,
      failures: failuresOf(id),
    };
    holdGesture(next);
    return next;
  };

  const place = (from: Gesture, deltaSec: number, snap: boolean) => {
    const { origin, grip } = from;
    const around = placed(pendingRef.current);
    const span = draggedOverlay({
      origin,
      grip,
      deltaSec,
      others: sharingRow(around, origin),
      endSec,
      ticks: snap ? snapTicksFor(program, around, origin.id) : [],
      pxPerSec,
    });
    holdGesture({ ...from, now: overlayAfter(origin, grip, span) });
  };

  const send = async ({ origin, grip, now, head }: Gesture) => {
    const { id } = origin;
    const change = overlayDragCommand(origin, grip, now);
    if (!change) return;
    const command = overlayCommandAt(change, head, {
      start: now.start,
      end: now.end,
      originStart: origin.start,
      originEnd: origin.end,
    });
    const mine: Pending = { result: now, head, answer: null };
    const isLast = (edit: Pending) => pendingRef.current.get(id) === edit;
    const failedBefore = failuresOf(id);
    putPending(id, mine);
    const turn = sending.current.then(async () => {
      if (failuresOf(id) !== failedBefore) return;
      const reply = await editOverlay(projectPath, command);
      if (!reply) {
        failures.current.set(id, failedBefore + 1);
        putPending(id, null);
      } else if (isLast(mine)) {
        if (reply.queued || !reply.changed) return putPending(id, null);
        const answered = { ...mine, answer: reply };
        putPending(id, answered);
        setTimeout(() => isLast(answered) && putPending(id, null), CATCH_UP_MS);
      }
    });
    sending.current = turn;
    await turn;
  };

  const finish = (committed: boolean) => {
    const done = gestureRef.current;
    holdGesture(null);
    if (!done || !committed) return;
    const { id } = done.origin;
    const saved = overlays.find((overlay) => overlay.id === id);
    // Someone else changed it meanwhile, and theirs stands, or what it began from was refused.
    const stale =
      !saved ||
      done.failures !== failuresOf(id) ||
      (!pendingRef.current.has(id) &&
        !sameSpan(saved, done.origin) &&
        !sameSpan(saved, done.saved));
    if (!stale) void send(done);
  };

  return {
    gesture,
    /** The overlays where the gestures so far have them. */
    drawn: placed(pending).map((overlay) =>
      gesture?.origin.id === overlay.id
        ? withTimes(overlay, gesture.now)
        : overlay,
    ),
    dragged,
    /** For the overlay's `Clip`. */
    intents: {
      onDragStart: useStableCallback((id: string, grip: ClipGrip) => {
        if (!begin("drag", id, grip)) return false;
        dragged.current = true;
        selectOnTimeline({ kind: "overlay", id });
        return true;
      }),
      onDrag: useStableCallback(
        (_id: string, _grip: ClipGrip, { dx, alt }: ClipDrag) => {
          const from = gestureRef.current;
          if (from?.by !== "drag") return;
          const { snapEnabled } = useDawStore.getState();
          place(from, dx / pxPerSec, snapActive(snapEnabled, alt));
        },
      ),
      onDragEnd: useStableCallback(
        (_id: string, _grip: ClipGrip, committed: boolean) => {
          if (gestureRef.current?.by === "drag") finish(committed);
        },
      ),
      onNudge: useStableCallback((id: string, grip: ClipHandle, ms: number) => {
        const from = gestureRef.current ?? begin("keys", id, grip);
        // Keys do nothing during a drag.
        if (from?.by !== "keys" || from.origin.id !== id) return;
        const { origin, now } = from;
        const sofar =
          grip === "trim-in" ? now.start - origin.start : now.end - origin.end;
        place(from, sofar + ms / 1000, false);
      }),
      onNudgeEnd: useStableCallback(() => {
        if (gestureRef.current?.by === "keys") finish(true);
      }),
    },
  };
}
