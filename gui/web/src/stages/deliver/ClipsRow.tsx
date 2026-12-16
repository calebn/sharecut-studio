import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { InlineEdit } from "../../system/InlineEdit";
import { ScrubField } from "../../system/ScrubField";
import { Skeleton } from "../../system/Skeleton";
import { SystemIcon } from "../../system/SystemIcon";
import { formatSeconds } from "../../system/seconds";
import { VerbButton } from "../../system/VerbButton";
import { hintOf, iconOf, verbOf } from "../../system/verbDisplay";
import { Button, EmptyState, Menu, MenuItem } from "../../ui";
import { ClipTrimWave } from "./ClipTrimWave";
import {
  type ClipWord,
  normaliseWords,
  peaksForWindow,
  type TimeWindow,
  trimWindow,
} from "./clipTrim";
import { DeliverSection } from "./DeliverSection";
import {
  type Clip,
  clipSeconds,
  clipStrength,
  itemNames,
} from "./deliverLogic";

type Props = {
  clips: readonly Clip[];
  /** Episode length in seconds. */
  total: number;
  state?: "ready" | "loading";
  /** The clip whose In and Out are open for trimming. */
  trimming?: string | null;
  /** Episode words in seconds; the handles snap to them. Without them the handles move freely. */
  words?: readonly ClipWord[];
  /** Peaks spread evenly over the episode, 0 to 1. Without them the strip shows a flat line. */
  peaks?: readonly number[];
  onRetitle: (id: string, title: string) => void;
  onTrim: (id: string, edge: "start" | "end", at: number) => void;
  onPlay: (id: string) => void;
  onApprove: (id: string) => void;
  /** Puts an approved clip back to unapproved. Only offered while `editable`. */
  onUnapprove?: (id: string) => void;
  onRemove: (id: string) => void;
  onOpenInEdit: (id: string) => void;
  onFind: () => void;
  /** True while Find clips runs. */
  finding?: boolean;
  onTrimGesture?: (active: boolean) => void;
  /** False shows a clip's title as text and leaves out Approve. */
  editable?: boolean;
  /** True reports a retitle on Enter or when the field is left, not on every keystroke. */
  commitTitles?: boolean;
  selectedId?: string | null;
  onSelect?: (id: string) => void;
  focusClip?: { id: string; seq: number } | null;
  onFocusClipHandled?: () => void;
};

const shown = (
  { window }: { window: TimeWindow },
  clip: { start: number; end: number },
): TimeWindow => ({
  start: Math.min(window.start, clip.start),
  end: Math.max(window.end, clip.end),
});

const STRENGTH_NAME = ["Weak", "Fair", "Strong"] as const;

function ClipMenu({
  name,
  trimming,
  onTrim,
  onOpenInEdit,
  onRemove,
}: {
  name: string;
  trimming: boolean;
  onTrim: () => void;
  onOpenInEdit: () => void;
  onRemove: () => void;
}) {
  const [open, setOpen] = useState(false);
  const more = verbOf("more");
  const pick = (act: () => void) => () => {
    setOpen(false);
    act();
  };
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label={`${more.label} for ${name}`}
      trigger={(props) => (
        <Button
          {...props}
          aria-label={`${more.label} for ${name}`}
          title={`${more.label}${hintOf(more)}`}
        >
          <SystemIcon name={iconOf("more")} size={16} />
        </Button>
      )}
    >
      <MenuItem onSelect={pick(onTrim)}>
        {trimming ? "Done trimming" : "Trim"}
      </MenuItem>
      <MenuItem onSelect={pick(onOpenInEdit)}>Open in Edit</MenuItem>
      <MenuItem onSelect={pick(onRemove)}>{verbOf("remove").label}</MenuItem>
    </Menu>
  );
}

function TrimField({
  edge,
  name,
  value,
  total,
  onTrim,
}: {
  edge: "In" | "Out";
  name: string;
  value: number;
  total: number;
  onTrim: (at: number) => void;
}) {
  const [live, setLive] = useState<number | null>(null);
  return (
    <div className="dv-part-field">
      <span className="dv-part-label" aria-hidden="true">
        {edge}
      </span>
      <ScrubField
        label={`${edge} of ${name}`}
        value={live ?? value}
        min={0}
        max={total}
        step={0.1}
        unit="s"
        decimals={2}
        skipUnchanged
        commitOnUnmount
        onPreview={setLive}
        onCancel={() => setLive(null)}
        onCommit={(at) => {
          setLive(null);
          onTrim(at);
        }}
      />
    </div>
  );
}

/** Approved clips export with the episode. */
export function ClipsRow({
  clips,
  total,
  state = "ready",
  trimming: initialTrimming = null,
  words,
  peaks,
  onRetitle,
  onTrim,
  onPlay,
  onApprove,
  onUnapprove,
  onRemove,
  onOpenInEdit,
  onFind,
  finding = false,
  onTrimGesture,
  editable = true,
  commitTitles = false,
  selectedId = null,
  onSelect,
  focusClip = null,
  onFocusClipHandled,
}: Props) {
  const listRef = useRef<HTMLUListElement>(null);
  useLayoutEffect(() => {
    if (!focusClip) return;
    const card = Array.from(
      listRef.current?.querySelectorAll<HTMLElement>(".dv-clip") ?? [],
    ).find((el) => el.dataset.clipId === focusClip.id);
    onFocusClipHandled?.();
    if (!card) return;
    const target =
      card.querySelector<HTMLElement>(
        "input.dv-clip-title, button.dv-clip-title",
      ) ?? card.querySelector<HTMLElement>(".dv-clip-actions button, button");
    target?.focus();
    card.scrollIntoView?.({ block: "nearest" });
  }, [focusClip, onFocusClipHandled]);
  const sortedWords = useMemo(
    () => (words ? normaliseWords(words) : undefined),
    [words],
  );
  const [trimming, setTrimming] = useState<{
    id: string;
    window: TimeWindow;
  } | null>(() => {
    const clip = clips.find((c) => c.id === initialTrimming);
    return clip ? { id: clip.id, window: trimWindow(clip, total) } : null;
  });
  const names = itemNames(
    clips.map((c) => c.title),
    "clip",
  );
  const find = (
    <Button
      variant="link"
      aria-label="Find clips in this episode"
      disabledReason={finding ? "Finding clips…" : undefined}
      onClick={onFind}
    >
      Find clips
    </Button>
  );
  if (state === "loading") {
    return (
      <DeliverSection title="Clips">
        <Skeleton layout="cards" rows={3} />
      </DeliverSection>
    );
  }
  return (
    <DeliverSection title="Clips" action={clips.length > 0 ? find : undefined}>
      {clips.length === 0 ? (
        <EmptyState as="div">
          No clip ideas yet.
          {find}
        </EmptyState>
      ) : (
        <ul ref={listRef} className="dv-clips" data-focus-list="clips">
          {clips.map((clip, index) => {
            const name = names[index] ?? clip.title;
            const strength = clipStrength(clip.score);
            const active = trimming?.id === clip.id ? trimming : null;
            return (
              <li
                key={clip.id}
                className="dv-clip"
                data-clip-id={clip.id}
                data-approved={clip.approved || undefined}
                data-selected={selectedId === clip.id || undefined}
                onFocusCapture={() => onSelect?.(clip.id)}
              >
                <div className="dv-clip-wave">
                  <VerbButton
                    verb="play"
                    label={`Play ${name}`}
                    onClick={() => onPlay(clip.id)}
                  />
                </div>
                {editable && commitTitles ? (
                  <InlineEdit
                    commitOnUnmount
                    className="dv-clip-title"
                    label={`Title of ${name}`}
                    value={clip.title}
                    maxLength={200}
                    onCommit={(title) => onRetitle(clip.id, title)}
                  />
                ) : editable ? (
                  <input
                    className="dv-clip-title"
                    aria-label={`Title of ${name}`}
                    value={clip.title}
                    onChange={(event) => onRetitle(clip.id, event.target.value)}
                  />
                ) : (
                  <span className="dv-clip-title dv-clip-title--static">
                    {clip.title}
                  </span>
                )}
                {active ? (
                  <div className="dv-clip-trim">
                    <ClipTrimWave
                      name={name}
                      peaks={
                        peaks &&
                        peaksForWindow(peaks, total, shown(active, clip))
                      }
                      window={shown(active, clip)}
                      start={clip.start}
                      end={clip.end}
                      words={sortedWords}
                      onTrim={(edge, at) => onTrim(clip.id, edge, at)}
                      onGesture={onTrimGesture}
                    />
                    <TrimField
                      edge="In"
                      name={name}
                      value={clip.start}
                      total={total}
                      onTrim={(at) => onTrim(clip.id, "start", at)}
                    />
                    <TrimField
                      edge="Out"
                      name={name}
                      value={clip.end}
                      total={total}
                      onTrim={(at) => onTrim(clip.id, "end", at)}
                    />
                  </div>
                ) : null}
                <div className="dv-clip-meta">
                  <span className="sys-mono">
                    {formatSeconds(clipSeconds(clip))}
                  </span>
                  <span
                    className="dv-strength"
                    role="img"
                    aria-label={`${STRENGTH_NAME[strength - 1]} clip`}
                  >
                    {[1, 2, 3].map((bar) => (
                      <span
                        key={bar}
                        className="dv-strength-bar"
                        data-on={bar <= strength || undefined}
                      />
                    ))}
                  </span>
                </div>
                <div className="dv-clip-actions">
                  {clip.approved ? (
                    <>
                      <span
                        className="dv-clip-approved"
                        tabIndex={-1}
                        data-focus-key={`clip:${clip.id}:approve`}
                      >
                        <SystemIcon name={iconOf("approve")} size={14} />
                        Approved
                      </span>
                      {editable && onUnapprove ? (
                        <Button
                          data-focus-key={`clip:${clip.id}:unapprove`}
                          data-focus-then={`clip:${clip.id}:approve`}
                          aria-label={`Unapprove ${name}`}
                          onClick={() => onUnapprove(clip.id)}
                        >
                          Unapprove
                        </Button>
                      ) : null}
                    </>
                  ) : editable ? (
                    <Button
                      data-focus-key={`clip:${clip.id}:approve`}
                      aria-label={`Approve ${name}`}
                      onClick={() => onApprove(clip.id)}
                    >
                      <SystemIcon name={iconOf("approve")} size={14} />
                      Approve
                    </Button>
                  ) : null}
                  <ClipMenu
                    name={name}
                    trimming={active !== null}
                    onTrim={() =>
                      setTrimming(
                        active
                          ? null
                          : { id: clip.id, window: trimWindow(clip, total) },
                      )
                    }
                    onOpenInEdit={() => onOpenInEdit(clip.id)}
                    onRemove={() => onRemove(clip.id)}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </DeliverSection>
  );
}
