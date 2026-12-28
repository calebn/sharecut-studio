import {
  type ComponentProps,
  type SyntheticEvent,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  emptySlotBuffers,
  markSlotBufferArrived,
  markSlotBufferFailed,
  markSlotBufferReady,
  planSlotBuffers,
  type SlotVideo,
  samePiece,
  shownSlotBuffer,
  type UpcomingVideo,
  waitsAtJump,
} from "../video/slotBuffers";
import { slotLookProps } from "./slotLookProps";
import {
  attachVideoElementClockSync,
  releaseVideoOnceGone,
  type VideoClockSyncOptions,
} from "./videoElementSync";

/** `HTMLMediaElement.readyState` */
const HAS_LENGTH = 1;
const HAS_FRAME = 2;
const SAME_FRAME_SEC = 0.01;

/** How long the last frame may stand in for one that does not come. */
const HOLD_MS = 1000;

const PLACES = [0, 1] as const;

export type BufferedVideoProps = Pick<
  ComponentProps<"video">,
  "className" | "style"
> & {
  readonly "data-fit"?: string;
  readonly "data-framed"?: string;
  /** What plays now, or null where there is no picture. */
  readonly video: SlotVideo | null;
  readonly upcoming: UpcomingVideo | null;
  /** How `video` follows the sound. A new object binds the element again. */
  readonly clock: VideoClockSyncOptions;
  /** A new number starts over with new elements. */
  readonly reloadEpoch: number;
  readonly srcOf?: (url: string) => string;
  /** The one that plays has its frame. */
  readonly onArrive: () => void;
  /** `ahead`: only the piece that was loading for later. */
  readonly onFail: (url: string, ahead: boolean) => void;
};

/**
 * Plays a camera picture along with the sound in two `<video>` elements: while one plays, the
 * other stands ready where the next piece comes in. Follows the clock imperatively, without
 * subscribing React render state to `playheadSec`.
 */
export function BufferedVideo({
  video,
  upcoming: wanted,
  clock,
  reloadEpoch,
  srcOf = (url) => url,
  onArrive,
  onFail,
  ...drawn
}: BufferedVideoProps) {
  const videoRefs = useRef<[HTMLVideoElement | null, HTMLVideoElement | null]>([
    null,
    null,
  ]);
  // The same functions for good, so that a ref ends only with its element.
  const [videoRefAt] = useState(() =>
    PLACES.map((index) => (element: HTMLVideoElement) => {
      videoRefs.current[index] = element;
      return () => {
        videoRefs.current[index] = null;
        releaseVideoOnceGone(element);
      };
    }),
  );
  const [lastBuffers, setBuffers] = useState(() =>
    emptySlotBuffers(reloadEpoch),
  );
  // Asked for again only when the show gets there.
  const [failedAhead, setFailedAhead] = useState<string | null>(null);
  const ahead = (url: string) => `${reloadEpoch} ${url}`;
  const upcoming =
    wanted && ahead(wanted.surface.url) === failedAhead ? null : wanted;
  const buffers = planSlotBuffers(lastBuffers, {
    epoch: reloadEpoch,
    video,
    upcoming: upcoming?.surface ?? null,
  });
  if (buffers !== lastBuffers) setBuffers(buffers);
  const { playing } = buffers;
  const shown = shownSlotBuffer(buffers);

  const videoUrl = video?.url ?? null;

  const hasLoaded = (url: string) => {
    setFailedAhead((last) => (last === ahead(url) ? null : last));
  };
  const arrive = (url: string) => {
    if (buffers.arrived && buffers.items[playing]?.hasPicture) return;
    setBuffers((last) => markSlotBufferArrived(last, url));
    hasLoaded(url);
    onArrive();
  };
  const latest = useRef({ arrive, buffers });
  useEffect(() => {
    latest.current = { arrive, buffers };
  });

  useEffect(() => {
    const element = videoRefs.current[playing];
    if (!element || !videoUrl) {
      return undefined;
    }
    const { fileTimeAt } = clock;
    const leave = attachVideoElementClockSync(element, {
      ...clock,
      fileTimeAt:
        fileTimeAt &&
        ((showSec) => {
          const file = fileTimeAt(showSec);
          const place = file && { showSec, fileSec: file.sec, rate: file.rate };
          // The other element is there already, and takes over.
          return place && waitsAtJump(latest.current.buffers, place)
            ? null
            : file;
        }),
    });
    // One that was ready is where it should be, or the clock has just sent it there.
    if (element.readyState >= HAS_FRAME && !element.seeking) {
      latest.current.arrive(videoUrl);
    }
    return leave;
  }, [clock, playing, reloadEpoch, videoUrl]);

  // The next piece stands at the frame it comes in with, also where it was used before.
  const upcomingSec = upcoming?.startSec ?? 0;
  // Not the one whose last frame is still on screen.
  const upcomingIndex = buffers.items.findIndex(
    (item, index) =>
      index !== playing &&
      index !== shown &&
      item &&
      upcoming &&
      samePiece(item.surface, upcoming.surface),
  );
  const upcomingVideo = upcoming?.surface ?? null;
  const sendUpcoming = useCallback(() => {
    const element = videoRefs.current[upcomingIndex];
    if (!element || !upcomingVideo || element.readyState < HAS_LENGTH) return;
    // A file can end a frame early, and no browser seeks past its end.
    const sec = Math.min(upcomingSec, element.duration || upcomingSec);
    if (Math.abs(element.currentTime - sec) > SAME_FRAME_SEC) {
      element.currentTime = sec;
    }
    if (element.readyState < HAS_FRAME || element.seeking) return;
    // Only when it changes something: React can undo a change of the next render for the
    // sake of an update that changed nothing.
    const { buffers: now } = latest.current;
    if (markSlotBufferReady(now, upcomingVideo) !== now) {
      setBuffers((last) => markSlotBufferReady(last, upcomingVideo));
    }
  }, [upcomingIndex, upcomingSec, upcomingVideo]);
  useEffect(sendUpcoming, [sendUpcoming]);

  // Some browsers say nothing of a first frame before they play.
  const waitingUrl = shown === playing ? null : videoUrl;
  useEffect(() => {
    if (waitingUrl === null) return undefined;
    const timer = window.setTimeout(
      () =>
        setBuffers((last) => markSlotBufferArrived(last, waitingUrl, false)),
      HOLD_MS,
    );
    return () => window.clearTimeout(timer);
  }, [waitingUrl]);

  return PLACES.map((index) => {
    const item = buffers.items[index];
    if (!item) return null;
    const { url } = item.surface;
    const isPlaying = index === playing;
    // The one that waits, or still holds its last frame, lies as its own piece does.
    const look = (isPlaying && video?.look) || item.surface.look;
    const hasFrame = ({
      currentTarget,
      type,
    }: SyntheticEvent<HTMLVideoElement>) => {
      // Also one whose first frame took longer than the last one is held.
      if (isPlaying && type === "loadeddata") hasLoaded(url);
      if (index === upcomingIndex) sendUpcoming();
      else if (isPlaying && !currentTarget.seeking) arrive(url);
    };
    return (
      <video
        // Each keeps its place, because a video that moves starts over.
        key={[reloadEpoch, index, item.element].join("-")}
        ref={videoRefAt[index]}
        {...drawn}
        {...(look && slotLookProps(look))}
        src={srcOf(url)}
        data-media-kind="video"
        data-pending={index !== shown || undefined}
        data-has-picture={item.hasPicture || undefined}
        muted
        playsInline
        preload={index === upcomingIndex ? "auto" : "metadata"}
        aria-hidden="true"
        tabIndex={-1}
        onLoadedMetadata={index === upcomingIndex ? sendUpcoming : undefined}
        onSeeked={hasFrame}
        onLoadedData={hasFrame}
        onError={() => {
          setBuffers((last) => markSlotBufferFailed(last, index, url));
          if (!isPlaying) setFailedAhead(ahead(url));
          // The same file on screen has its picture.
          if (isPlaying || url !== videoUrl) onFail(url, !isPlaying);
        }}
      />
    );
  });
}
