import { runPointerCommand } from "../commands/pointer";
import { seekTransport } from "../commands/seek";
import { useDawStore } from "../state/dawStore";
import type {
  ChapterMarker,
  Selection,
  SocialClipView,
  TimelineComment,
} from "../types/project";
import type { ClippingFlag } from "./clippingFlags";

export function seekOnTimeline(sec: number) {
  void seekTransport(sec, { shownOn: ["timeline"] });
}

export function selectOnTimeline(selection: Selection, seekSec?: number) {
  useDawStore.getState().setSelection(selection, { shownOn: ["timeline"] });
  if (seekSec !== undefined) seekOnTimeline(seekSec);
}

export function selectChapterOnTimeline(ch: ChapterMarker) {
  selectOnTimeline({ kind: "chapter", id: ch.title, time: ch.time }, ch.time);
}

export function selectSocialOnTimeline(clip: SocialClipView) {
  selectOnTimeline({ kind: "social", id: clip.id }, clip.start);
}

export function selectCommentOnTimeline(c: TimelineComment) {
  selectOnTimeline({ kind: "comment", id: c.id }, c.timeline_start);
  runPointerCommand("stage.review", { section: "queue" });
}

export function selectClippingOnTimeline(flag: ClippingFlag) {
  selectOnTimeline({ kind: "track", trackId: flag.trackId }, flag.start);
}
