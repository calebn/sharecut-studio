import { jsonEqual } from "../utils/jsonEqual";
import type { FilePlace } from "./cameraTimeline";
import type { FitMode } from "./compositorLayout";
import {
  type MonitorSlotMediaInput,
  resolveSlotLayersAt,
  slotFileTime,
} from "./monitorSlotMedia";

/** How far ahead of the picture the next piece of a file is loaded, in seconds to wait. */
const LOOK_AHEAD_SEC = 3;
const LOOK_STEP_SEC = 0.5;
/**
 * Halving a step this often finds where the next piece starts to within a millisecond or
 * two, so that looking again does not move the file that waits there.
 */
const HALVINGS = 9;

/** A smaller step in a file is drift or rounding, which the clock evens out without a seek. */
const SMALL_STEP_SEC = 0.1;

/** How a picture lies in its slot. */
export type SlotLook = {
  readonly fit: FitMode;
  /** The CSS variables of its crop, left out where it has none. */
  readonly crop?: Readonly<Record<string, string>>;
};

/** A stretch of the show that plays one file. */
export type SlotVideo = {
  readonly url: string;
  /** The camera file it is from: only a frame of the same one stands in for it. */
  readonly quickFp?: string | null;
  /** Left out for a file that runs with the show. */
  readonly place?: FilePlace;
  /** Left out where every file of the slot lies in it alike. */
  readonly look?: SlotLook;
};

/** Whether the file runs on from one place to the other, without a jump. */
function runsOn(a: FilePlace | undefined, b: FilePlace | undefined): boolean {
  if (!a || !b) return true;
  const step = (from: FilePlace, to: FilePlace) =>
    Math.abs(
      from.fileSec + (to.showSec - from.showSec) * from.rate - to.fileSec,
    );
  // The speed can change where they meet, so only the earlier one leads to the other.
  return Math.min(step(a, b), step(b, a)) <= SMALL_STEP_SEC;
}

/** The same file after a jump is another piece. */
export function samePiece(a: SlotVideo, b: SlotVideo): boolean {
  return a.url === b.url && runsOn(a.place, b.place);
}

/** The next piece that a slot plays, and the second of it where the show comes in. */
export type UpcomingVideo = {
  readonly surface: SlotVideo;
  readonly startSec: number;
};

export type UpcomingVideoReader = (
  showSec: number,
  playbackRate: number,
) => UpcomingVideo | null;

/**
 * Finds what plays after the piece on screen: past the end of that piece, a cut or in the
 * camera's next file. *videoAt* says what plays at a show second, and at which of its own.
 * It looks again only every half second and past each piece, and answers the same object in
 * between.
 */
export function createUpcomingReader(
  videoAt: (
    showSec: number,
  ) => { readonly surface: SlotVideo; readonly sec: number } | null,
): UpcomingVideoReader {
  const look = (fromSec: number, playbackRate: number) => {
    let shown = videoAt(fromSec)?.surface;
    const nextAt = (showSec: number) => {
      const found = showSec >= 0 ? videoAt(showSec) : null;
      return found && !(shown && samePiece(shown, found.surface))
        ? found
        : null;
    };
    for (let ahead = LOOK_STEP_SEC; ahead <= LOOK_AHEAD_SEC; ) {
      let atSec = fromSec + ahead * playbackRate;
      let next = nextAt(atSec);
      if (next) {
        let step = (LOOK_STEP_SEC * playbackRate) / 2;
        for (let i = 0; i < HALVINGS; step /= 2, i += 1) {
          const sooner = nextAt(atSec - step);
          if (sooner) {
            next = sooner;
            atSec -= step;
          }
        }
        const { surface, sec } = next;
        return { atSec, video: { surface, startSec: Math.max(0, sec) } };
      }
      shown = videoAt(atSec)?.surface ?? shown;
      ahead += LOOK_STEP_SEC;
    }
    return null;
  };

  let lookedAt: string | null = null;
  let found: ReturnType<typeof look> = null;
  return (showSec, playbackRate) => {
    if (playbackRate === 0) return null;
    const at = `${Math.floor(showSec / LOOK_STEP_SEC)} ${playbackRate}`;
    const passed = found && (showSec - found.atSec) * playbackRate >= 0;
    if (at !== lookedAt || passed) {
      lookedAt = at;
      found = look(showSec, playbackRate);
    }
    return found?.video ?? null;
  };
}

/** What *entry* of the monitor plays next. */
export function createUpcomingVideoReader(
  entry: MonitorSlotMediaInput,
  failedUrls: readonly string[],
): UpcomingVideoReader {
  return createUpcomingReader((showSec) => {
    const surface = resolveSlotLayersAt(entry, showSec, failedUrls).video;
    const file = slotFileTime(entry, showSec);
    return (
      surface && { surface, sec: (file?.sec ?? 0) - surface.segmentStartSec }
    );
  });
}

type SlotBuffer = {
  readonly surface: SlotVideo;
  /** Has been on screen, so it has a frame, though maybe one of another moment. */
  readonly hasPicture: boolean;
  /** Stands at the frame it comes in with. */
  readonly ready: boolean;
  readonly failed: boolean;
  /** Counts the elements of this place: one that failed loads nothing any more. */
  readonly element: number;
};

type BufferIndex = 0 | 1;
type Items = readonly [SlotBuffer | null, SlotBuffer | null];

/**
 * The two `<video>` elements of a slot. One plays, and the other has the next piece ready or
 * holds its last frame until the one that plays has the right frame.
 */
export type SlotBuffers = {
  readonly epoch: number;
  readonly playing: BufferIndex;
  /** The one that plays has reached its moment. */
  readonly arrived: boolean;
  /** The other one was on screen just before. */
  readonly held: boolean;
  readonly items: Items;
};

export function emptySlotBuffers(epoch: number): SlotBuffers {
  return {
    epoch,
    playing: 0,
    arrived: false,
    held: false,
    items: [null, null],
  };
}

function otherOf(index: BufferIndex): BufferIndex {
  return index === 0 ? 1 : 0;
}

function withItem(items: Items, index: BufferIndex, item: SlotBuffer): Items {
  return index === 0 ? [item, items[1]] : [items[0], item];
}

/** *items* with *surface* to load at *index*, where *before* says what is there now. */
function put(
  items: Items,
  index: BufferIndex,
  surface: SlotVideo,
  before: Items = items,
): Items {
  const last = before[index];
  return withItem(items, index, {
    surface,
    hasPicture: false,
    ready: false,
    failed: false,
    element: last ? last.element + (last.failed ? 1 : 0) : 0,
  });
}

function holds(item: SlotBuffer | null, video: SlotVideo | null): boolean {
  return (
    item !== null &&
    !item.failed &&
    video !== null &&
    samePiece(item.surface, video)
  );
}

/** Whether *item* can take over at once at a jump in the file that plays. */
function readyFor(item: SlotBuffer | null, video: SlotVideo): boolean {
  return holds(item, video) && item?.ready === true;
}

/** The file that plays goes on with *video*, which can be a jump in it. */
function goOn(
  last: SlotBuffers,
  here: SlotBuffer,
  video: SlotVideo,
): SlotBuffers {
  const { items, playing } = last;
  const [from, to] = [here.surface.place, video.place];
  if (
    from?.showSec === to?.showSec &&
    from?.fileSec === to?.fileSec &&
    from?.rate === to?.rate &&
    jsonEqual(here.surface.look, video.look)
  ) {
    return last;
  }
  return {
    ...last,
    items: withItem(items, playing, { ...here, surface: video }),
  };
}

function play(last: SlotBuffers, video: SlotVideo): SlotBuffers {
  const { items, playing } = last;
  const other = otherOf(playing);
  const here = items[playing];
  // A seek in a file that has loaded is quicker than to wait for the other one.
  if (
    here &&
    !here.failed &&
    here.surface.url === video.url &&
    (samePiece(here.surface, video) || !readyFor(items[other], video))
  ) {
    return goOn(last, here, video);
  }
  /** Whether the frame of *index* can stand in for one of *video*. */
  const standsIn = (index: BufferIndex) =>
    items[index]?.hasPicture === true &&
    items[index].surface.quickFp === video.quickFp;
  const next = { ...last, arrived: false };
  if (holds(items[other], video)) {
    return { ...next, playing: other, held: standsIn(playing) };
  }
  return standsIn(playing)
    ? { ...next, playing: other, held: true, items: put(items, other, video) }
    : {
        ...next,
        held: last.held && standsIn(other),
        items: put(items, playing, video),
      };
}

/** Behind a hole in the picture only the next piece stays. */
function rest(last: SlotBuffers, upcoming: SlotVideo | null): SlotBuffers {
  const { epoch, items, playing } = last;
  const other = otherOf(playing);
  const kept = ([other, playing] as const).find((index) =>
    holds(items[index], upcoming),
  );
  if (kept === other && !items[playing]) return last;
  if (kept === undefined) {
    return items[0] || items[1] ? emptySlotBuffers(epoch) : last;
  }
  return {
    ...emptySlotBuffers(epoch),
    playing: otherOf(kept),
    items: kept === 0 ? [items[0], null] : [null, items[1]],
  };
}

/** The buffers with *video* playing and *upcoming* loading; the same object when nothing changes. */
export function planSlotBuffers(
  last: SlotBuffers,
  {
    epoch,
    video,
    upcoming,
  }: {
    readonly epoch: number;
    readonly video: SlotVideo | null;
    readonly upcoming: SlotVideo | null;
  },
): SlotBuffers {
  // Each reload starts with elements of its own.
  const start = last.epoch === epoch ? last : emptySlotBuffers(epoch);
  const next = video ? play(start, video) : rest(start, upcoming);
  const { arrived, items, playing } = next;
  const other = otherOf(playing);
  // While the other one still holds its frame, the next piece can wait.
  return upcoming &&
    (!video || arrived) &&
    !(video && samePiece(upcoming, video)) &&
    !holds(items[other], upcoming)
    ? { ...next, items: put(items, other, upcoming, start.items), held: false }
    : next;
}

/** The buffer to show: the one that plays, or the last one until that has its frame. */
export function shownSlotBuffer({
  arrived,
  held,
  playing,
}: SlotBuffers): BufferIndex {
  return held && !arrived ? otherOf(playing) : playing;
}

/** Says that the one that plays *url* is at its moment, or is shown without its frame. */
export function markSlotBufferArrived(
  buffers: SlotBuffers,
  url: string,
  hasFrame = true,
): SlotBuffers {
  const { arrived, items, playing } = buffers;
  const item = items[playing];
  if (!item || item.failed || item.surface.url !== url) return buffers;
  const hasPicture = item.hasPicture || hasFrame;
  if (arrived && item.hasPicture === hasPicture) return buffers;
  return {
    ...buffers,
    arrived: true,
    items: withItem(items, playing, { ...item, hasPicture }),
  };
}

/** Says that the one that waits stands where *video* comes in. */
export function markSlotBufferReady(
  buffers: SlotBuffers,
  video: SlotVideo,
): SlotBuffers {
  const other = otherOf(buffers.playing);
  const item = buffers.items[other];
  if (!item || item.ready || !holds(item, video)) return buffers;
  return {
    ...buffers,
    items: withItem(buffers.items, other, { ...item, ready: true }),
  };
}

/** Says that the element at *index* could not load *url*. */
export function markSlotBufferFailed(
  buffers: SlotBuffers,
  index: BufferIndex,
  url: string,
): SlotBuffers {
  const item = buffers.items[index];
  if (item?.surface.url !== url) return buffers;
  return {
    ...buffers,
    items: withItem(buffers.items, index, { ...item, failed: true }),
  };
}

/** Whether the file jumps to *place* and the element that waits already stands there. */
export function waitsAtJump(buffers: SlotBuffers, place: FilePlace): boolean {
  const { items, playing } = buffers;
  const here = items[playing]?.surface;
  return (
    here !== undefined &&
    !runsOn(here.place, place) &&
    readyFor(items[otherOf(playing)], { ...here, place })
  );
}
