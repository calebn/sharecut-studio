import {
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
  useEffect,
} from "react";
import { findChapterByTarget } from "../../state/deliverLinks";
import type { FieldKey } from "../../types/feedView";
import type { OutputId } from "../../types/stage";
import type { Chapter, Clip } from "./deliverLogic";
import { KEY } from "./feedLogic";

type Params = {
  guest: boolean;
  loading: boolean;
  openOutput: OutputId | null;
  pendingDeliverItem: {
    readonly output: OutputId;
    readonly item: string;
  } | null;
  setPendingDeliverItem: (next: null) => void;
  chapters: readonly Chapter[];
  clips: readonly Clip[];
  expanded: { transcript: boolean; daw: boolean };
  setDeliverView: (patch: {
    expanded?: { transcript: boolean; daw: boolean };
  }) => void;
  focusChapter: (id: string, part: "title" | "time", select: boolean) => void;
  onSelectChapter?: (chapter: Chapter | null) => void;
  onSelectClip?: (id: string | null) => void;
  setFocusClip: Dispatch<SetStateAction<{ id: string; seq: number } | null>>;
  setFocusFeedField: Dispatch<
    SetStateAction<{ key: FieldKey; seq: number } | null>
  >;
  setFocusPartInSeq: Dispatch<SetStateAction<number>>;
  setLocalTranscriptFocus: Dispatch<SetStateAction<boolean>>;
  setDawFormatFocusSeq: Dispatch<SetStateAction<number>>;
  setBenchStatus: Dispatch<SetStateAction<string | null>>;
  focusSeqRef: MutableRefObject<number>;
  announce: (text: string) => void;
};

/**
 * Resolves a queued deep-link item (`deliver/<output>/<item>`) once its output opens,
 * setting missing-item bench status when a chapter or clip no longer exists.
 */
export function useDeliverItemTarget({
  guest,
  loading,
  openOutput,
  pendingDeliverItem,
  setPendingDeliverItem,
  chapters,
  clips,
  expanded,
  setDeliverView,
  focusChapter,
  onSelectChapter,
  onSelectClip,
  setFocusClip,
  setFocusFeedField,
  setFocusPartInSeq,
  setLocalTranscriptFocus,
  setDawFormatFocusSeq,
  setBenchStatus,
  focusSeqRef,
  announce,
}: Params): void {
  useEffect(() => {
    setBenchStatus(null);
  }, [openOutput, setBenchStatus]);

  useEffect(() => {
    if (
      guest ||
      loading ||
      !pendingDeliverItem ||
      openOutput !== pendingDeliverItem.output
    ) {
      return;
    }
    const { output, item } = pendingDeliverItem;
    setPendingDeliverItem(null);
    if (output === "chapters") {
      const match = findChapterByTarget(chapters, item);
      if (match) {
        setBenchStatus(null);
        onSelectChapter?.(match);
        focusChapter(match.id, "title", true);
      } else {
        onSelectChapter?.(null);
        setBenchStatus("That chapter was removed.");
        announce("That chapter was removed.");
      }
      return;
    }
    if (output === "clips") {
      const match = clips.find((clip) => clip.id === item);
      if (match) {
        setBenchStatus(null);
        onSelectClip?.(match.id);
        setFocusClip({ id: match.id, seq: focusSeqRef.current++ });
      } else {
        onSelectClip?.(null);
        setBenchStatus("That clip was removed.");
        announce("That clip was removed.");
      }
      return;
    }
    if (output === "feed" && item === "intro") {
      setBenchStatus(null);
      setFocusFeedField({ key: KEY.intro, seq: focusSeqRef.current++ });
      return;
    }
    if (output === "episode") {
      setBenchStatus(null);
      if (item === "part") {
        setFocusPartInSeq((n) => n + 1);
      } else if (item === "transcript") {
        if (!expanded.transcript) {
          setDeliverView({ expanded: { ...expanded, transcript: true } });
        }
        setLocalTranscriptFocus(true);
      } else if (item === "daw") {
        if (!expanded.daw) {
          setDeliverView({ expanded: { ...expanded, daw: true } });
        }
        setDawFormatFocusSeq((n) => n + 1);
      }
    }
  }, [
    announce,
    chapters,
    clips,
    expanded,
    focusChapter,
    focusSeqRef,
    guest,
    loading,
    onSelectChapter,
    onSelectClip,
    openOutput,
    pendingDeliverItem,
    setBenchStatus,
    setDawFormatFocusSeq,
    setDeliverView,
    setFocusClip,
    setFocusFeedField,
    setFocusPartInSeq,
    setLocalTranscriptFocus,
    setPendingDeliverItem,
  ]);
}
