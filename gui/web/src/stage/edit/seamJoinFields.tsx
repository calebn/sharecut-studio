import { useEffect, useRef, useState } from "react";
import {
  ROLL_QUEUED_MESSAGE,
  rollSeam,
  rollSkipMessage,
  setSeamJoin,
} from "../../commands/seamCommands";
import { clampClipFades } from "../../edit/fadeLimits";
import {
  appliedJoinLength,
  joinRenderNote,
  projectJoinDraft,
} from "../../edit/joinRender";
import { joinTypeChoices, joinTypeLabel } from "../../edit/joinType";
import { type RollJoinInterval, rollJoinInterval } from "../../edit/rollLimits";
import { type Seam, seamById } from "../../edit/seam";
import { canApplyPass12 } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import type { InspectorSection } from "../../system/InspectorSheet";
import { ScrubField } from "../../system/ScrubField";
import { SystemIcon } from "../../system/SystemIcon";
import type { JoinMode, ProjectView } from "../../types/project";
import { SegmentedControl, ToggleButton } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { joinModeOf } from "../../utils/editMarkerRegistry";
import { note } from "./sheetNote";
import { useSeamReplay } from "./useSeamReplay";

type Rows = InspectorSection["rows"];

const NO_ROOM_NOTE = "The clips leave no room to roll";

const CROSSFADE_BLOCKED_REASON: Record<string, string> = {
  not_abutting: "the clips do not touch",
  no_fade_out: "the left clip has no fade-out",
  no_fade_in: "this clip has no fade-in",
  no_headroom: "the recordings have no room past the cut to overlap",
};

const SCOPE_NAME = { start: "Start join", end: "End join" } as const;

export type SeamJoinScope = keyof typeof SCOPE_NAME;

export type SeamJoinFields = {
  seam: Seam;
  project: ProjectView;
  scope: SeamJoinScope | null;
  editable: boolean;
  busy: boolean;
  mode: JoinMode;
  interval: RollJoinInterval | null;
  originEnd: number;
  sinceOpenSec: number;
  error: string | null;
  supersede: () => void;
  setType: (mode: JoinMode) => Promise<void>;
  length: {
    range: ReturnType<typeof appliedJoinLength>;
    max: number;
    crossfade: boolean;
    draft: number | null;
    reducedOut: number;
    blocked: string | null;
    preview: (value: number) => void;
    commit: (value: number) => Promise<void>;
    cancel: () => void;
  };
  offset: {
    valueMs: number;
    draftMs: number | null;
    roomToRoll: boolean;
    preview: (value: number) => void;
    commit: (value: number) => Promise<void>;
    cancel: () => void;
  };
};

const named = (f: SeamJoinFields, label: string) =>
  f.scope ? `${SCOPE_NAME[f.scope]} ${label.toLowerCase()}` : label;
const rowId = (f: SeamJoinFields, id: string) =>
  f.scope ? `${f.scope}-${id}` : id;

export function useSeamJoinFields(
  seamId: string | null,
  scope: SeamJoinScope | null = null,
  host?: { busy: boolean; onEdit: () => void; resetKey: string },
): SeamJoinFields | null {
  const {
    project,
    projectPath,
    guestMode,
    shareCapabilities,
    busy: joinBusy,
  } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
    guestMode: s.guestMode,
    shareCapabilities: s.shareCapabilities,
    busy: s.joinMutationInFlight,
  }));
  const [draftMs, setDraftMs] = useState<number | null>(null);
  const [draftOffsetMs, setDraftOffsetMs] = useState<number | null>(null);
  const [origin, setOrigin] = useState<{ id: string; end: number } | null>(
    null,
  );
  const gesture = useRef<Seam | null>(null);
  const seen = useRef<{ id: string; end: number; start: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const shownId = useRef(seamId);
  const replay = useSeamReplay();
  const seam = project && seamId ? seamById(project, seamId) : null;
  const rightId = seam?.right.id ?? null;

  useEffect(() => {
    shownId.current = seamId;
    setDraftMs(null);
    setDraftOffsetMs(null);
    setError(null);
    gesture.current = null;
    const live = useDawStore.getState();
    const opened =
      live.project && seamId ? seamById(live.project, seamId) : null;
    setOrigin(opened ? { id: opened.id, end: opened.left.source_end } : null);
    return () => {
      const live = useDawStore.getState();
      if (live.joinDraft?.id === rightId) live.setJoinDraft(null);
      if (live.rollPreview?.rightClipId === rightId) live.setRollPreview(null);
    };
  }, [seamId, rightId]);

  const resetKey = host?.resetKey;
  useEffect(() => {
    setError(null);
  }, [resetKey]);

  const seamKey = seam?.id;
  const leftEnd = seam?.left.source_end;
  const rightStart = seam?.right.source_start;
  useEffect(() => {
    const before = seen.current;
    if (
      seamKey === undefined ||
      leftEnd === undefined ||
      rightStart === undefined
    ) {
      seen.current = null;
      return;
    }
    seen.current = { id: seamKey, end: leftEnd, start: rightStart };
    if (before?.id !== seamKey) return;
    const trimmed = leftEnd - before.end;
    if (Math.abs(rightStart - before.start) > 1e-9 || Math.abs(trimmed) < 1e-9)
      return;
    setOrigin((was) =>
      was?.id === seamKey ? { id: seamKey, end: was.end + trimmed } : was,
    );
  }, [seamKey, leftEnd, rightStart]);

  if (!seam || !project) return null;
  const busy = joinBusy || (host?.busy ?? false);
  const beginEdit = () => host?.onEdit();

  const editable = canApplyPass12(projectPath, guestMode, shareCapabilities);
  const { left, right } = seam;
  const mode = joinModeOf(right);
  const range = appliedJoinLength(left, right);
  const { max } = range;
  const crossfade = mode === "crossfade";
  const draft = crossfade ? draftMs : null;
  const reducedOut =
    draft !== null
      ? clampClipFades(
          draft,
          right.fade_out_ms,
          right.source_end - right.source_start,
        ).outMs
      : right.fade_out_ms;
  const blocked = right.join_crossfade_blocked
    ? (CROSSFADE_BLOCKED_REASON[right.join_crossfade_blocked] ??
      right.join_crossfade_blocked)
    : null;
  const interval = rollJoinInterval(
    project.clips.tracks[seam.trackId] ?? [],
    left.id,
    right.id,
  );
  const originEnd = origin?.id === seam.id ? origin.end : left.source_end;
  const sinceOpenSec = left.source_end - originEnd;
  const offsetMs = Math.round(sinceOpenSec * 1e6) / 1e3;

  const clearDraft = () => {
    setDraftMs(null);
    const live = useDawStore.getState();
    if (live.joinDraft?.id === right.id) live.setJoinDraft(null);
  };
  const tell = (message: string | null) => {
    if (shownId.current === seam.id) setError(message);
  };
  const settle = (result: Awaited<ReturnType<typeof setSeamJoin>>) => {
    if (result.status === "failed") tell(result.message);
  };
  const setType = async (next: JoinMode) => {
    beginEdit();
    setError(null);
    settle(await replay.commit(seam.id, () => setSeamJoin(seam, next, null)));
  };
  const preview = (value: number) => {
    beginEdit();
    replay.supersede();
    setDraftMs(value);
    if (crossfade) {
      useDawStore.getState().setJoinDraft(projectJoinDraft(left, right, value));
    }
  };
  const commit = async (value: number) => {
    beginEdit();
    clearDraft();
    setError(null);
    settle(await replay.commit(seam.id, () => setSeamJoin(seam, mode, value)));
  };

  const clearOwnedRollPreview = (targetRightId: string) => {
    const live = useDawStore.getState();
    if (live.rollPreview?.rightClipId === targetRightId) {
      live.setRollPreview(null);
    }
  };
  const clearOffsetDraft = () => {
    gesture.current = null;
    setDraftOffsetMs(null);
    clearOwnedRollPreview(right.id);
  };
  const previewOffset = (value: number) => {
    beginEdit();
    replay.supersede();
    gesture.current ??= seam;
    setDraftOffsetMs(value);
    const snapshot = gesture.current;
    useDawStore.getState().setRollPreview({
      trackId: snapshot.trackId,
      leftClipId: snapshot.left.id,
      rightClipId: snapshot.right.id,
      deltaSec: originEnd + value / 1000 - snapshot.left.source_end,
      fromLeftEndSec: snapshot.left.source_end,
    });
  };
  const commitOffset = async (value: number) => {
    beginEdit();
    const snapshot = gesture.current ?? seam;
    gesture.current = null;
    setDraftOffsetMs(null);
    setError(null);
    const deltaSec = originEnd + value / 1000 - snapshot.left.source_end;
    const deltaMs = deltaSec * 1000;
    const hadPreview =
      useDawStore.getState().rollPreview?.rightClipId === snapshot.right.id;
    const willSend =
      Math.abs(deltaMs) >= 0.05 && editable && !busy && interval !== null;
    if (hadPreview || willSend) {
      useDawStore.getState().setRollPreview({
        trackId: snapshot.trackId,
        leftClipId: snapshot.left.id,
        rightClipId: snapshot.right.id,
        deltaSec,
        fromLeftEndSec: snapshot.left.source_end,
      });
    }
    try {
      const result = await replay.commit(seam.id, () =>
        rollSeam(snapshot, deltaMs),
      );
      if (result.status === "failed") {
        if (shownId.current === seam.id) setError(result.message);
        else if (useDawStore.getState().projectPath === projectPath)
          useDawStore
            .getState()
            .announceStatus(result.message, { tone: "error" });
      } else if (result.status === "queued") tell(ROLL_QUEUED_MESSAGE);
      else if (result.status === "skipped")
        tell(rollSkipMessage(snapshot, deltaMs));
    } finally {
      clearOwnedRollPreview(snapshot.right.id);
    }
  };

  return {
    seam,
    project,
    scope,
    editable,
    busy,
    mode,
    interval,
    originEnd,
    sinceOpenSec,
    error,
    supersede: replay.supersede,
    setType,
    length: {
      range,
      max,
      crossfade,
      draft,
      reducedOut,
      blocked,
      preview,
      commit,
      cancel: clearDraft,
    },
    offset: {
      valueMs: offsetMs,
      draftMs: draftOffsetMs,
      roomToRoll: interval !== null && interval.hi > interval.lo,
      preview: previewOffset,
      commit: commitOffset,
      cancel: clearOffsetDraft,
    },
  };
}

export function joinTypeRows(
  f: SeamJoinFields,
  waitDescription: string | undefined,
): Rows {
  if (!f.scope) return [];
  const label = SCOPE_NAME[f.scope];
  const id = rowId(f, "type");
  if (!f.editable) return [{ id, label, control: joinTypeLabel(f.mode) }];
  return [
    {
      id,
      label,
      control: (
        <SegmentedControl label={label}>
          {joinTypeChoices(f.seam).map((option) => (
            <ToggleButton
              key={option.value}
              quiet
              pressed={option.value === f.mode}
              tip={option.label}
              aria-label={option.label}
              disabledReason={f.busy ? BUSY_REASON : undefined}
              aria-describedby={waitDescription}
              onClick={() => void f.setType(option.value)}
            >
              <SystemIcon name={option.icon} size={16} />
            </ToggleButton>
          ))}
        </SegmentedControl>
      ),
    },
  ];
}

export function joinLengthRows(
  f: SeamJoinFields,
  waitDescription: string | undefined,
): Rows {
  const { range, max, crossfade, draft, reducedOut, blocked } = f.length;
  const { left, right } = f.seam;
  const notes = [
    draft !== null && !right.join_crossfade_blocked
      ? `Draft overlap ${projectJoinDraft(left, right, draft).join_crossfade_ms ?? 0} ms.`
      : joinRenderNote(right, range.saved),
    blocked && !crossfade ? `Crossfade is off here: ${blocked}.` : null,
  ].filter((line): line is string => !!line);
  const label = named(f, "Length");
  return [
    ...(f.mode === "cut" || max < range.min
      ? []
      : [
          {
            id: rowId(f, "length"),
            label,
            control: (
              <ScrubField
                subject={f.seam.right.id}
                label={label}
                value={draft ?? range.saved}
                unit="ms"
                step={1}
                decimals={0}
                integerOnly
                min={range.min}
                max={max}
                readOnly={!f.editable || f.busy}
                describedBy={waitDescription}
                onPreview={f.length.preview}
                onCommit={(value) => void f.length.commit(value)}
                onCancel={f.length.cancel}
              />
            ),
          },
        ]),
    ...(notes.length
      ? [
          {
            id: rowId(f, "notes"),
            control: note(notes.join(" "), "status"),
          },
        ]
      : []),
    ...(draft !== null && reducedOut < right.fade_out_ms
      ? [
          {
            id: rowId(f, "fadeWarning"),
            control: note(
              `This length also reduces the right clip fade-out to ${reducedOut} ms.`,
              "status",
            ),
          },
        ]
      : []),
  ];
}

export function joinOffsetRows(
  f: SeamJoinFields,
  waitDescription: string | undefined,
): Rows {
  const { interval } = f;
  if (!interval) return [];
  const { valueMs, draftMs, roomToRoll } = f.offset;
  const label = named(f, "Offset");
  return [
    {
      id: rowId(f, "offset"),
      label,
      control: (
        <ScrubField
          subject={f.seam.right.id}
          label={label}
          value={draftMs ?? valueMs}
          unit="ms"
          step={1}
          decimals={1}
          min={valueMs + interval.lo * 1000}
          max={valueMs + interval.hi * 1000}
          defaultValue={0}
          readOnly={!f.editable || f.busy || !roomToRoll}
          describedBy={roomToRoll ? waitDescription : undefined}
          onPreview={f.offset.preview}
          onCommit={(value) => void f.offset.commit(value)}
          onCancel={f.offset.cancel}
        />
      ),
    },
    ...(roomToRoll
      ? []
      : [{ id: rowId(f, "offsetNote"), control: note(NO_ROOM_NOTE) }]),
  ];
}
