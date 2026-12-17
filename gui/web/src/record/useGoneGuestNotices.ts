import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { isGone, isRecorded } from "../system/roomGone";
import type { RoomPhase } from "../system/roomPhase";
import type { RoomPerson } from "../system/roomViewModel";
import {
  GONE_GUEST_SEEN_MS,
  type GoneGuestNotice,
  goneGuestKey,
} from "./goneGuestNotices";
import { useRecordHostStore } from "./hostStore";

function pageVisible(): boolean {
  return (
    typeof document === "undefined" || document.visibilityState === "visible"
  );
}

/**
 * Host Record stage hook: returns inline notices for recorded guests whose tile
 * is currently replaced by an Invite slot, and clears each notice once the host
 * dismisses it, views it visibly for `GONE_GUEST_SEEN_MS` (pausing on hidden
 * tab, hover, or focus), or the guest rejoins.
 */
export function useGoneGuestNotices(
  people: readonly RoomPerson[],
  phase: RoomPhase,
): {
  notices: readonly GoneGuestNotice[];
  ownedLeftTexts: ReadonlySet<string>;
  dismiss: (key: string) => void;
  setHovered: (key: string, hovered: boolean) => void;
  setFocused: (key: string, focused: boolean) => void;
} {
  const goneGuests = useRecordHostStore((s) => s.goneGuests);
  const storeDismiss = useRecordHostStore((s) => s.dismissGoneGuest);

  const goneKeysNow = useMemo(() => {
    const keys = new Set<string>();
    for (const person of people) {
      if (isRecorded(person) && isGone(person, phase) && person.id != null) {
        keys.add(
          goneGuestKey(
            person.id,
            person.presence === "declined" ? "declined" : "left",
          ),
        );
      }
    }
    return keys;
  }, [people, phase]);

  const notices = useMemo(
    () => goneGuests.active.filter((item) => goneKeysNow.has(item.key)),
    [goneGuests.active, goneKeysNow],
  );
  const noticeKeySig = notices.map((item) => item.key).join("\0");

  const ownedLeftTexts = useMemo(
    () => new Set(goneGuests.ownedLeftByParticipant.values()),
    [goneGuests.ownedLeftByParticipant],
  );

  const [visible, setVisible] = useState(pageVisible);
  useEffect(() => {
    if (typeof document === "undefined") return;
    const onVisibility = () => setVisible(pageVisible());
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);

  const [hoveredKeys, setHoveredKeys] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [focusedKeys, setFocusedKeys] = useState<ReadonlySet<string>>(
    () => new Set(),
  );

  const setHovered = useCallback((key: string, hovered: boolean) => {
    setHoveredKeys((prev) => {
      if (prev.has(key) === hovered) return prev;
      const next = new Set(prev);
      if (hovered) next.add(key);
      else next.delete(key);
      return next;
    });
  }, []);

  const setFocused = useCallback((key: string, focused: boolean) => {
    setFocusedKeys((prev) => {
      if (prev.has(key) === focused) return prev;
      const next = new Set(prev);
      if (focused) next.add(key);
      else next.delete(key);
      return next;
    });
  }, []);

  const dismiss = useCallback(
    (key: string) => {
      setHoveredKeys((prev) => {
        if (!prev.has(key)) return prev;
        const next = new Set(prev);
        next.delete(key);
        return next;
      });
      setFocusedKeys((prev) => {
        if (!prev.has(key)) return prev;
        const next = new Set(prev);
        next.delete(key);
        return next;
      });
      storeDismiss(key);
    },
    [storeDismiss],
  );

  // Track remaining visible dwell per notice so hovering/focusing/hiding pauses without losing progress.
  const remainingRef = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    const remaining = remainingRef.current;
    const activeKeys = noticeKeySig ? noticeKeySig.split("\0") : [];
    const activeSet = new Set(activeKeys);
    for (const key of remaining.keys()) {
      if (!activeSet.has(key)) remaining.delete(key);
    }
    if (!visible || activeKeys.length === 0) return;

    const startedAt = new Map<string, number>();
    const timers: ReturnType<typeof setTimeout>[] = [];
    const now = Date.now();

    for (const key of activeKeys) {
      if (hoveredKeys.has(key) || focusedKeys.has(key)) {
        continue;
      }
      const left = remaining.get(key) ?? GONE_GUEST_SEEN_MS;
      remaining.set(key, left);
      startedAt.set(key, now);
      timers.push(
        setTimeout(() => {
          remaining.delete(key);
          dismiss(key);
        }, left),
      );
    }

    return () => {
      const elapsedAt = Date.now();
      for (const timer of timers) clearTimeout(timer);
      for (const [key, start] of startedAt) {
        const prev = remaining.get(key);
        if (prev !== undefined) {
          remaining.set(key, Math.max(0, prev - (elapsedAt - start)));
        }
      }
    };
  }, [noticeKeySig, visible, hoveredKeys, focusedKeys, dismiss]);

  return { notices, ownedLeftTexts, dismiss, setHovered, setFocused };
}
