import { useState } from "react";
import {
  approveClip,
  type Clip,
  removeClip,
  restoreClip,
  retitleClip,
  trimClip,
  unapproveClip,
} from "./deliverLogic";
import type { DeliverNotices } from "./useDeliverNotices";
import { useWriteBack } from "./useWriteBack";

export function useClipEdits({
  initialClips,
  onClips,
  onClipRestore,
  total,
  notices,
}: {
  initialClips: readonly Clip[];
  onClips?: (clips: readonly Clip[]) => void;
  onClipRestore?: (clip: Clip) => void;
  total: number;
  notices: DeliverNotices;
}) {
  const [clips, setClips] = useState<readonly Clip[]>(initialClips);
  const [trimming, setTrimming] = useState(false);
  const [settled, setSettled] = useState(clips);
  if (!trimming && settled !== clips) setSettled(clips);
  const liveClipsRef = useWriteBack(settled, onClips, clips);
  const apply = (change: (now: readonly Clip[]) => readonly Clip[]) => {
    liveClipsRef.current = change(liveClipsRef.current);
    setClips(liveClipsRef.current);
  };
  const remove = (id: string) => {
    const index = clips.findIndex((c) => c.id === id);
    const gone = clips[index];
    if (!gone) return;
    setClips((now) => removeClip(now, id));
    notices.notify(`Removed ${gone.title}`, () => {
      setClips((now) => restoreClip(now, gone, index));
      onClipRestore?.(gone);
    });
  };
  return {
    clips,
    setTrimming,
    remove,
    retitle: (id: string, title: string) =>
      apply((now) => retitleClip(now, id, title)),
    trim: (id: string, edge: "start" | "end", at: number) =>
      apply((now) => trimClip(now, id, edge, at, total)),
    approve: (id: string) => apply((now) => approveClip(now, id)),
    unapprove: (id: string) => apply((now) => unapproveClip(now, id)),
  };
}
