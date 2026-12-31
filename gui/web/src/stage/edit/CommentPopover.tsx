import {
  type KeyboardEvent,
  type RefObject,
  useEffect,
  useMemo,
  useRef,
} from "react";
import type { AnchorExclusion, DialogAnchor } from "../../ui/useAnchoredPanel";
import { useModalOpen } from "../../ui/useModalOpen";
import { CommentPanel } from "./CommentPanel";
import { CommentThread } from "./CommentThread";

const FLOATING_BAR = ".sys-actions--floating";

export interface CommentPopoverAnchor {
  /** The comment's pin. */
  readonly ref: RefObject<HTMLElement | null>;
  readonly moves: readonly unknown[];
  readonly clearTop: () => number;
}

/**
 * The comment popover (spec-edit INS-COMMENT): the shared comment card in a
 * 320 px top-layer panel beside the pin. It stays mounted, hidden, while the
 * pin is off screen so a reply draft survives.
 */
export function CommentPopover({
  commentId,
  anchor,
  root,
  panelRef,
  away,
  onClose,
}: {
  commentId: string;
  anchor: CommentPopoverAnchor;
  root: HTMLElement | null;
  panelRef: RefObject<HTMLDivElement | null>;
  /** The pin is off screen. */
  away: boolean;
  onClose: () => void;
}) {
  const exclusion = useMemo<AnchorExclusion>(
    () => ({
      elements: () => [root?.querySelector(FLOATING_BAR)],
      withinRef: { current: root },
    }),
    [root],
  );
  const placement = useMemo<DialogAnchor>(
    () => ({
      reason:
        "The comment stays beside its pin so the moment it is about stays in view.",
      ref: anchor.ref,
      exclusion,
      moves: anchor.moves,
      clearTop: anchor.clearTop,
    }),
    [anchor.ref, anchor.moves, anchor.clearTop, exclusion],
  );
  const modalOpen = useModalOpen();
  const hidden = away || modalOpen;
  const focused = useRef(false);
  useEffect(() => {
    const panel = panelRef.current;
    if (hidden || focused.current || !panel) return;
    focused.current = true;
    (
      panel.querySelector<HTMLElement>("textarea") ??
      panel.querySelector<HTMLElement>(".dialog-close")
    )?.focus({ preventScroll: true });
  }, [hidden, panelRef]);
  const onEscape = (event: KeyboardEvent<HTMLElement>) => {
    const field = event.target;
    if (field instanceof HTMLTextAreaElement && field.value.trim()) {
      panelRef.current
        ?.querySelector<HTMLElement>(".dialog-close")
        ?.focus({ preventScroll: true });
      return;
    }
    onClose();
  };
  return (
    <CommentPanel
      label="Comment"
      anchor={placement}
      away={away}
      panelRef={panelRef}
      onClose={onClose}
      onEscape={onEscape}
    >
      <CommentThread key={commentId} commentId={commentId} />
    </CommentPanel>
  );
}
