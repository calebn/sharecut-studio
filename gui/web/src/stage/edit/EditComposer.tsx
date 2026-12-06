import {
  type RefObject,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { registerEditComposer } from "../../commands/editComposerMount";
import { isGuestSession } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import { openerControl } from "../../ui/pressedControl";
import type { DialogAnchor } from "../../ui/useAnchoredPanel";
import { useCommentComposer } from "../hosts/useCommentComposer";
import { CommentPanel } from "./CommentPanel";

const PLAYER = ".stage-frame-player";
const COMMENT_BUTTON = ".sys-player-comment";
const FLOATING_BAR = ".sys-actions--floating";
const WORKSPACE = ".edit-workspace";
const REGIONS = [".timeline-scroll[tabindex]", ".edit-script", WORKSPACE];

const rendered = (el: Element | null): el is HTMLElement =>
  el instanceof HTMLElement &&
  el.isConnected &&
  (typeof el.checkVisibility === "function"
    ? el.checkVisibility()
    : el.getClientRects().length > 0);

function stageRegion(): HTMLElement | null {
  for (const selector of REGIONS) {
    const el = document.querySelector<HTMLElement>(selector);
    if (rendered(el)) {
      if (!el.hasAttribute("tabindex")) el.tabIndex = -1;
      return el;
    }
  }
  return null;
}

function elementRef<T extends Element>(
  find: () => T | null,
): RefObject<T | null> {
  return {
    get current() {
      return find();
    },
    set current(_value) {},
  };
}

function useComposerAnchor(): DialogAnchor {
  return useMemo(
    () => ({
      reason:
        "The comment field stays beside the Player so the time it lands on stays in view.",
      ref: elementRef<HTMLElement>(
        () =>
          document.querySelector<HTMLElement>(PLAYER) ??
          document.querySelector<HTMLElement>(WORKSPACE),
      ),
      exclusion: {
        elements: () => [document.querySelector(FLOATING_BAR)],
        withinRef: elementRef(() => document.documentElement),
      },
      prefer: "above",
      align: "end",
      rect: () => {
        const player = document.querySelector<HTMLElement>(PLAYER);
        if (player) {
          const button = player.querySelector<HTMLElement>(COMMENT_BUTTON);
          return (rendered(button) ? button : player).getBoundingClientRect();
        }
        const box = document
          .querySelector<HTMLElement>(WORKSPACE)
          ?.getBoundingClientRect();
        return box
          ? {
              left: box.right,
              right: box.right,
              top: box.bottom,
              bottom: box.bottom,
            }
          : null;
      },
    }),
    [],
  );
}

export function EditComposer({ guestShare = false }: { guestShare?: boolean }) {
  const { shell, projectPath, guestMode } = useDaw((s) => ({
    shell: s.shellBreakpoint,
    projectPath: s.projectPath,
    guestMode: s.guestMode,
  }));
  const guest = isGuestSession(projectPath, guestMode, guestShare);
  const open = useDawStore((s) => s.commentDraft !== null);
  const docked = shell === "phone";
  const opener = useRef<HTMLElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const dock = useRef<HTMLDivElement | null>(null);
  const mountedOpen = useRef(open);
  const anchor = useComposerAnchor();
  const { composer, collapse } = useCommentComposer({
    guest,
    listen: false,
    docked,
    alwaysOpen: false,
    keepOnClose: true,
    returnFocus: () => {
      const was = opener.current;
      return rendered(was) ? was : stageRegion();
    },
  });
  useEffect(registerEditComposer, []);
  useLayoutEffect(() => {
    const arrived = mountedOpen.current;
    mountedOpen.current = false;
    if (!open || arrived) return;
    const control = openerControl();
    const inside =
      control &&
      (panel.current?.contains(control) || dock.current?.contains(control));
    opener.current = inside ? opener.current : control;
  }, [open]);
  if (!composer) return null;
  if (docked)
    return (
      <div
        ref={dock}
        role="region"
        aria-label="New comment"
        className="edit-compose"
        data-docked=""
      >
        {composer}
      </div>
    );
  return (
    <CommentPanel
      label="New comment"
      className="sys-inspector--compose"
      anchor={anchor}
      panelRef={panel}
      onClose={collapse}
      onEscape={collapse}
    >
      {composer}
    </CommentPanel>
  );
}
