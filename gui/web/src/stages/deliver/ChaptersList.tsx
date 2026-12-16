import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { InlineEdit } from "../../system/InlineEdit";
import { ScrubField } from "../../system/ScrubField";
import { Skeleton } from "../../system/Skeleton";
import { SystemIcon } from "../../system/SystemIcon";
import { formatClock } from "../../system/seconds";
import { VerbButton } from "../../system/VerbButton";
import { hintOf, iconOf, verbOf } from "../../system/verbDisplay";
import { Button, EmptyState } from "../../ui";
import { chapterInSecond, chapterSecond } from "../../utils/chapterRules";
import { chapterTitle } from "../../utils/chapterTitle";
import { DeliverSection } from "./DeliverSection";
import { type Chapter, itemNames, snapToSentenceStart } from "./deliverLogic";

export type ChapterFocus = {
  id: string;
  part: "title" | "time";
  select: boolean;
};

type Props = {
  chapters: readonly Chapter[];
  /** Episode length in seconds. */
  total: number;
  /** Seconds where a sentence begins; dragging a time snaps to the nearest. Without them it moves freely. */
  sentenceStarts?: readonly number[];
  state?: "ready" | "loading";
  onRetitle: (id: string, title: string) => void | false;
  onRetime: (id: string, at: number) => void;
  onPlayFrom: (at: number) => void;
  onRemove: (id: string) => void;
  onAdd: () => void;
  focus?: ChapterFocus | null;
  onFocused?: () => void;
  selectedId?: string | null;
  onSelect?: (id: string) => void;
};

function ChapterTime({
  id,
  label,
  at,
  total,
  starts,
  others,
  onRetime,
}: {
  id: string;
  label: string;
  at: number;
  total: number;
  starts: readonly number[];
  others: readonly Chapter[];
  onRetime: (at: number) => void;
}) {
  const [preview, setPreview] = useState<number | null>(null);
  const free = useMemo(
    () =>
      starts.filter(
        (s) =>
          chapterSecond(s) === chapterSecond(at) ||
          !chapterInSecond(others, s, id),
      ),
    [starts, others, id, at],
  );
  return (
    <ScrubField
      label={label}
      value={preview ?? at}
      format={formatClock}
      unit="s"
      decimals={3}
      skipUnchanged
      commitOnUnmount
      min={0}
      max={total}
      step={0.1}
      snap={free.length > 0 ? (v) => snapToSentenceStart(free, v) : undefined}
      onPreview={setPreview}
      onCancel={() => setPreview(null)}
      onCommit={(next) => {
        setPreview(null);
        if (next !== at) onRetime(next);
      }}
    />
  );
}

/** In Edit they stay markers you can move. */
export function ChaptersList({
  chapters,
  total,
  sentenceStarts = [],
  state = "ready",
  onRetitle,
  onRetime,
  onPlayFrom,
  onRemove,
  onAdd,
  focus = null,
  onFocused,
  selectedId = null,
  onSelect,
}: Props) {
  const listRef = useRef<HTMLUListElement>(null);
  useLayoutEffect(() => {
    if (!focus) return;
    const row = Array.from(
      listRef.current?.querySelectorAll<HTMLElement>(".dv-chapter") ?? [],
    ).find((el) => el.dataset.chapterId === focus.id);
    const target = row?.querySelector<HTMLElement>(
      focus.part === "title" ? ".dv-chapter-title" : "[role='spinbutton']",
    );
    onFocused?.();
    if (!target) return;
    target.focus();
    if (target instanceof HTMLInputElement) {
      const end = target.value.length;
      target.setSelectionRange(focus.select ? 0 : end, end);
    }
    target.scrollIntoView?.({ block: "nearest" });
  }, [focus, onFocused]);
  const add = verbOf("addChapter");
  const names = itemNames(
    chapters.map((c) => chapterTitle(c.title)),
    "chapter",
  );
  const addButton = (
    <Button onClick={onAdd} title={`${add.label}${hintOf(add)}`}>
      <SystemIcon name={iconOf("addChapter")} size={14} />
      Add at playhead
    </Button>
  );
  if (state === "loading") {
    return (
      <DeliverSection title="Chapters">
        <Skeleton layout="list" rows={3} />
      </DeliverSection>
    );
  }
  return (
    <DeliverSection title="Chapters">
      {chapters.length === 0 ? (
        <EmptyState as="div">
          Chapters help listeners skip around.
          {addButton}
        </EmptyState>
      ) : (
        <>
          <ul ref={listRef} className="dv-chapters" data-focus-list="chapters">
            {chapters.map((chapter, index) => (
              <li
                key={chapter.id}
                className="dv-chapter"
                data-chapter-id={chapter.id}
                data-selected={selectedId === chapter.id || undefined}
                onFocusCapture={() => onSelect?.(chapter.id)}
              >
                <ChapterTime
                  id={chapter.id}
                  label={`Time of ${names[index]}`}
                  at={chapter.at}
                  total={total}
                  starts={sentenceStarts}
                  others={chapters}
                  onRetime={(at) => onRetime(chapter.id, at)}
                />
                <InlineEdit
                  commitOnUnmount
                  trim={chapterTitle}
                  className="dv-chapter-title"
                  label={`Title of ${names[index]}`}
                  placeholder={`Chapter ${index + 1}`}
                  value={chapter.title}
                  onCommit={(title) => onRetitle(chapter.id, title)}
                />
                <VerbButton
                  verb="play"
                  label={`Play from ${names[index]}`}
                  onClick={() => onPlayFrom(chapter.at)}
                />
                <VerbButton
                  verb="remove"
                  label={`Remove ${names[index]}`}
                  onClick={() => onRemove(chapter.id)}
                />
              </li>
            ))}
          </ul>
          {addButton}
        </>
      )}
    </DeliverSection>
  );
}
