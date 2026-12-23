import {
  type MonitorSlotMediaInput,
  type MonitorVideoSurface,
  resolveSlotLayersAt,
  slotFileTime,
} from "./monitorSlotMedia";

/** How far ahead of the picture the next piece of a file is loaded, in seconds to wait. */
const LOOK_AHEAD_SEC = 3;
const LOOK_STEP_SEC = 0.5;
/** Halving a step this often finds where the next piece starts to within a frame. */
const HALVINGS = 6;

/** The next piece that a slot plays, and the second of it where the show comes in. */
export type UpcomingVideo = {
  readonly surface: MonitorVideoSurface;
  readonly startSec: number;
};

/**
 * Finds what *entry* plays after the piece on screen: past the end of that piece, a cut or
 * in the camera's next file.
 * It looks again only every half second, and answers the same object in between.
 */
export function createUpcomingVideoReader(
  entry: MonitorSlotMediaInput | undefined,
  failedUrls: readonly string[],
): (showSec: number, playbackRate: number) => UpcomingVideo | null {
  const videoAt = (sec: number) =>
    resolveSlotLayersAt(entry, sec, failedUrls).video;

  const look = (fromSec: number, playbackRate: number) => {
    const nowUrl = videoAt(fromSec)?.url;
    const stepSec = LOOK_STEP_SEC * playbackRate;
    for (let ahead = LOOK_STEP_SEC; ahead <= LOOK_AHEAD_SEC; ) {
      const foundSec = fromSec + ahead * playbackRate;
      const surface = foundSec >= 0 ? videoAt(foundSec) : null;
      if (surface && surface.url !== nowUrl) {
        let startSec = foundSec;
        for (let step = stepSec / 2, i = 0; i < HALVINGS; step /= 2, i += 1) {
          if (videoAt(startSec - step)?.url === surface.url) startSec -= step;
        }
        const file = slotFileTime(entry, startSec);
        const localSec = (file?.sec ?? 0) - surface.segmentStartSec;
        return { surface, startSec: Math.max(0, localSec) };
      }
      ahead += LOOK_STEP_SEC;
    }
    return null;
  };

  let lookedAt: string | null = null;
  let found: UpcomingVideo | null = null;
  return (showSec, playbackRate) => {
    if (!entry || playbackRate === 0) return null;
    const step = Math.floor(showSec / LOOK_STEP_SEC);
    const at = `${step} ${playbackRate}`;
    if (at !== lookedAt) {
      lookedAt = at;
      found = look(step * LOOK_STEP_SEC, playbackRate);
    }
    return found;
  };
}

type SlotBuffer = {
  readonly surface: MonitorVideoSurface;
  /** Has been on screen, so it has a frame, though maybe one of another moment. */
  readonly hasPicture: boolean;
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

/** *items* with *surface* to load at *index*, where *before* says what is there now. */
function put(
  items: Items,
  index: BufferIndex,
  surface: MonitorVideoSurface,
  before: Items = items,
): Items {
  const last = before[index];
  const item = {
    surface,
    hasPicture: false,
    failed: false,
    element: last ? last.element + (last.failed ? 1 : 0) : 0,
  };
  return index === 0 ? [item, items[1]] : [items[0], item];
}

function holds(item: SlotBuffer | null, url: string | undefined): boolean {
  return item !== null && !item.failed && item.surface.url === url;
}

function play(last: SlotBuffers, video: MonitorVideoSurface): SlotBuffers {
  const { items, playing } = last;
  if (holds(items[playing], video.url)) return last;
  const other = otherOf(playing);
  /** Whether the frame of *index* can stand in for one of *video*. */
  const standsIn = (index: BufferIndex) =>
    items[index]?.hasPicture === true &&
    items[index].surface.quickFp === video.quickFp;
  const next = { ...last, arrived: false };
  if (holds(items[other], video.url)) {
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
function rest(
  last: SlotBuffers,
  upcoming: MonitorVideoSurface | null,
): SlotBuffers {
  const { epoch, items, playing } = last;
  const other = otherOf(playing);
  const kept = ([other, playing] as const).find((index) =>
    holds(items[index], upcoming?.url),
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

function markFailed(
  buffers: SlotBuffers,
  failedUrls: readonly string[],
): SlotBuffers {
  const mark = (item: SlotBuffer | null) =>
    item && !item.failed && failedUrls.includes(item.surface.url)
      ? { ...item, failed: true }
      : item;
  const [first, second] = buffers.items;
  const items: Items = [mark(first), mark(second)];
  return items[0] === first && items[1] === second
    ? buffers
    : { ...buffers, items };
}

/** The buffers with *video* playing and *upcoming* loading; the same object when nothing changes. */
export function planSlotBuffers(
  last: SlotBuffers,
  {
    epoch,
    video,
    upcoming,
    failedUrls = [],
  }: {
    readonly epoch: number;
    readonly video: MonitorVideoSurface | null;
    readonly upcoming: MonitorVideoSurface | null;
    readonly failedUrls?: readonly string[];
  },
): SlotBuffers {
  // Each reload starts with elements of its own.
  const start =
    last.epoch === epoch
      ? markFailed(last, failedUrls)
      : emptySlotBuffers(epoch);
  const next = video ? play(start, video) : rest(start, upcoming);
  const { arrived, items, playing } = next;
  const other = otherOf(playing);
  // While the other one still holds its frame, the next piece can wait.
  return upcoming &&
    (!video || arrived) &&
    upcoming.url !== video?.url &&
    !holds(items[other], upcoming.url)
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

/** Says that the one that plays *url* is at its moment. */
export function markSlotBufferArrived(
  buffers: SlotBuffers,
  url: string,
): SlotBuffers {
  const { arrived, items, playing } = buffers;
  const item = items[playing];
  if (arrived || !item || !holds(item, url)) return buffers;
  const seen = { ...item, hasPicture: true };
  return {
    ...buffers,
    arrived: true,
    items: playing === 0 ? [seen, items[1]] : [items[0], seen],
  };
}
