import type { CSSProperties, RefObject } from "react";
import { memo, useEffect, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import type { SessionClient, SessionSelection } from "../types/session";
import { useStableCallback } from "../utils/useStableCallback";
import { resolvePresenceAnchor, transcriptWordPresenceAnchor } from "./anchors";
import { presenceColorVar } from "./colors";
import { createCursorMotion } from "./cursorMotion";
import { hasPointer, isLaneCursor, lanePointerPoint } from "./lanePointer";
import { usePersonIdentity } from "./personIdentity";
import { useShowOthersPointers } from "./pointerPreference";
import { sessionClientList } from "./roster";
import { useLivePresenceClients } from "./useLivePresenceClients";

type Props = {
  rootRef: RefObject<HTMLElement | null>;
};

type GhostRowProps = {
  client: SessionClient;
  /** Whether this client's pointer is drawn: they have one and the viewer shows pointers. */
  pointer: boolean;
  cursorEls: RefObject<Map<string, HTMLDivElement>>;
  selEls: RefObject<Map<string, HTMLDivElement>>;
};

/**
 * One remote client's ghost cursor/selection markup. Memoised so a
 * `PresenceDelta` that replaces only one roster entry (`presence/roster.ts`'s
 * `applyPresenceDelta`) re-renders only that client's row: `PresenceGhostLayer`
 * passes each `others` element straight through, and every other client keeps
 * its prior object identity (`SessionRoster`'s per-entry stability).
 */
const GhostRow = memo(function GhostRow({
  client: c,
  pointer,
  cursorEls,
  selEls,
}: GhostRowProps) {
  const { name } = usePersonIdentity(c.client_id);
  return (
    <div>
      {pointer ? (
        <div
          className="presence-cursor presence-cursor--ghost"
          ref={(el) => {
            if (el) {
              cursorEls.current.set(c.client_id, el);
            } else {
              cursorEls.current.delete(c.client_id);
            }
          }}
          style={
            {
              "--presence-color": presenceColorVar(c.meta?.color_index),
            } as CSSProperties
          }
        >
          <span className="presence-cursor-tag">{name}</span>
        </div>
      ) : null}
      {wordSelectionAnchors(c.meta?.selection) ? (
        <div
          className="presence-selection presence-selection--ghost"
          ref={(el) => {
            if (el) {
              selEls.current.set(c.client_id, el);
            } else {
              selEls.current.delete(c.client_id);
            }
          }}
          style={
            {
              "--presence-color": presenceColorVar(c.meta?.color_index),
            } as CSSProperties
          }
        />
      ) : null}
    </div>
  );
});

type AnchorCache = { anchor: string; el: HTMLElement };

function wordSelectionAnchors(
  sel: SessionSelection | null | undefined,
): { start: string; end: string } | null {
  if (
    (sel?.kind !== "transcriptWord" && sel?.kind !== "transcriptRange") ||
    !sel.track_id ||
    sel.word_index == null
  ) {
    return null;
  }
  const endIdx =
    sel.kind === "transcriptRange"
      ? (sel.word_end ?? sel.word_index)
      : sel.word_index;
  return {
    start: transcriptWordPresenceAnchor(
      sel.track_id,
      sel.source_id ?? null,
      sel.word_index,
    ),
    end: transcriptWordPresenceAnchor(
      sel.track_id,
      sel.source_id ?? null,
      endIdx,
    ),
  };
}

function resolveCached(
  cache: Map<string, AnchorCache>,
  key: string,
  anchor: string,
  scope: ParentNode | Document,
): HTMLElement | null {
  const hit = cache.get(key);
  if (hit && hit.anchor === anchor && hit.el.isConnected) {
    return hit.el;
  }
  const el = resolvePresenceAnchor(scope, anchor);
  if (el) {
    cache.set(key, { anchor, el });
  } else {
    cache.delete(key);
  }
  return el;
}

function unionRect(
  a: DOMRect,
  b: DOMRect,
): {
  left: number;
  top: number;
  width: number;
  height: number;
} {
  const left = Math.min(a.left, b.left);
  const top = Math.min(a.top, b.top);
  const right = Math.max(a.right, b.right);
  const bottom = Math.max(a.bottom, b.bottom);
  return { left, top, width: right - left, height: bottom - top };
}

export function PresenceGhostLayer({ rootRef }: Props) {
  const sessionClients = useDawStore((s) =>
    sessionClientList(s.sessionClients),
  );
  const localClientId = useDawStore((s) => s.localClientId);
  const { others: live } = useLivePresenceClients(
    sessionClients,
    localClientId,
  );
  const showPointers = useShowOthersPointers();
  const pointerOf = (c: SessionClient) =>
    showPointers && hasPointer(c.meta?.cursor);
  const others = live.filter(
    (c) => pointerOf(c) || wordSelectionAnchors(c.meta?.selection),
  );
  const cursorEls = useRef<Map<string, HTMLDivElement>>(new Map());
  const selEls = useRef<Map<string, HTMLDivElement>>(new Map());
  const targetCache = useRef<Map<string, AnchorCache>>(new Map());
  const motion = useRef(createCursorMotion());
  const root = rootRef;

  const updateGhosts = useStableCallback(() => {
    const scope = root.current ?? document;
    const cache = targetCache.current;
    // Read every lane pointer's place before any write below, so each extra
    // person costs no extra layout.
    const lanesEl = timelineViewportRegistry.getLanesElement();
    const zoom = useDawStore.getState().zoomPxPerSec;
    const lanePoints = new Map<string, { left: number; top: number } | null>();
    for (const c of others) {
      const cursor = c.meta?.cursor;
      if (isLaneCursor(cursor)) {
        lanePoints.set(c.client_id, lanePointerPoint(cursor, lanesEl, zoom));
      }
    }
    for (const c of others) {
      const cursor = c.meta?.cursor;
      const el = cursorEls.current.get(c.client_id);
      if (isLaneCursor(cursor) && el) {
        const point = lanePoints.get(c.client_id);
        if (!point) {
          el.style.display = "none";
        } else {
          el.style.display = "";
          motion.current.step(
            c.client_id,
            point,
            el,
            `lane:${cursor.track_id}:${cursor.t_sec}:${cursor.lane_pos ?? ""}`,
          );
        }
      } else if (cursor?.anchor && el) {
        const target = resolveCached(cache, c.client_id, cursor.anchor, scope);
        const rect = target?.getBoundingClientRect();
        if (!rect || rect.width < 1 || rect.height < 1) {
          el.style.display = "none";
        } else {
          el.style.display = "";
          const x = cursor.x ?? 0.5;
          const y = cursor.y ?? 0.5;
          motion.current.step(
            c.client_id,
            {
              left: rect.left + rect.width * x,
              top: rect.top + rect.height * y,
            },
            el,
            `${cursor.anchor}:${x}:${y}`,
          );
        }
      }
      const words = wordSelectionAnchors(c.meta?.selection);
      const box = selEls.current.get(c.client_id);
      if (words && box) {
        const startEl = resolveCached(
          cache,
          `${c.client_id}:sel-start`,
          words.start,
          scope,
        );
        const endEl =
          words.end === words.start
            ? startEl
            : resolveCached(cache, `${c.client_id}:sel-end`, words.end, scope);
        const startRect = startEl?.getBoundingClientRect();
        const endRect = endEl?.getBoundingClientRect();
        if (
          !startRect ||
          startRect.width < 1 ||
          startRect.height < 1 ||
          !endRect
        ) {
          box.style.display = "none";
        } else {
          const r = unionRect(startRect, endRect);
          box.style.display = "";
          box.style.left = `${r.left}px`;
          box.style.top = `${r.top}px`;
          box.style.width = `${r.width}px`;
          box.style.height = `${r.height}px`;
        }
      }
    }
  });

  useEffect(() => {
    if (others.length === 0) {
      return;
    }
    let raf = 0;
    const tick = () => {
      updateGhosts();
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [others.length, root, updateGhosts]);

  if (others.length === 0) {
    return null;
  }

  return (
    <div className="presence-ghost-layer" aria-hidden>
      {others.map((c) => (
        <GhostRow
          key={c.client_id}
          client={c}
          pointer={pointerOf(c)}
          cursorEls={cursorEls}
          selEls={selEls}
        />
      ))}
    </div>
  );
}
