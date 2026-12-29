import {
  type Dispatch,
  type SetStateAction,
  useCallback,
  useRef,
  useState,
} from "react";
import type { ShareCopiedKey } from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";

const COPIED_MS = 2000;
const BLOCKED_MS = 30_000;

/**
 * Tracks copied / clipboard-blocked row state, turn ordering, and auto-clear
 * timers for share links inside ``ShareFlowProvider``.
 */
export function useShareCopyState(options: {
  announce: (message: string) => void;
  announceStatus: (message: string) => void;
  setStatus: Dispatch<SetStateAction<string | null>>;
}) {
  const { announce, announceStatus, setStatus } = options;
  const [copiedKey, setCopiedKey] = useState<ShareCopiedKey | null>(null);
  const [blockedKey, setBlockedKey] = useState<ShareCopiedKey | null>(null);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const blockedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const blockedLabel = useRef("Link");
  const copyTurn = useRef(0);
  const latestCopyStart = useRef(0);

  const clearCopiedTimer = useCallback(() => {
    if (copiedTimer.current) {
      clearTimeout(copiedTimer.current);
      copiedTimer.current = null;
    }
  }, []);

  const clearBlocked = useCallback(() => {
    if (blockedTimer.current) {
      clearTimeout(blockedTimer.current);
      blockedTimer.current = null;
    }
    setBlockedKey(null);
  }, []);

  const resetCopyState = useCallback(() => {
    clearCopiedTimer();
    setCopiedKey(null);
    clearBlocked();
  }, [clearBlocked, clearCopiedTimer]);

  const beginCopy = useCallback(() => {
    copyTurn.current += 1;
    latestCopyStart.current = copyTurn.current;
    return copyTurn.current;
  }, []);

  const markCopied = useCallback(
    (key: ShareCopiedKey) => {
      copyTurn.current += 1;
      clearCopiedTimer();
      clearBlocked();
      setCopiedKey(key);
      copiedTimer.current = setTimeout(() => setCopiedKey(null), COPIED_MS);
    },
    [clearBlocked, clearCopiedTimer],
  );

  const refuseCopy = useCallback((turn: number) => {
    if (turn !== copyTurn.current) return false;
    setCopiedKey(null);
    return true;
  }, []);

  const isCurrentTurn = useCallback(
    (turn: number) => turn === copyTurn.current,
    [],
  );

  const clearTurnCopied = useCallback(
    (turn: number) => {
      if (turn !== copyTurn.current) return;
      clearCopiedTimer();
      setCopiedKey(null);
    },
    [clearCopiedTimer],
  );

  const markBlocked = useCallback(
    (key: ShareCopiedKey, label: string, message: string) => {
      clearBlocked();
      blockedLabel.current = label;
      setBlockedKey(key);
      announce(message);
      blockedTimer.current = setTimeout(() => {
        blockedTimer.current = null;
        setBlockedKey(null);
        setStatus((now) => (now === message ? null : now));
        if (useDawStore.getState().statusAnnouncement === message)
          announceStatus("");
      }, BLOCKED_MS);
    },
    [announce, announceStatus, clearBlocked, setStatus],
  );

  return {
    copiedKey,
    blockedKey,
    blockedLabel,
    latestCopyStart,
    clearCopiedTimer,
    clearBlocked,
    resetCopyState,
    beginCopy,
    markCopied,
    refuseCopy,
    isCurrentTurn,
    clearTurnCopied,
    markBlocked,
  };
}
