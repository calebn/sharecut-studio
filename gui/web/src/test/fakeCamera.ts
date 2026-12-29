import type { MediaStreamTrackLike } from "../record/keeper/browserVideoCapture";

/** A camera whose copies can be made smaller, unless it is one that *stays* as it is. */
export function fakeCamera(width: number, height: number, stays = false) {
  const copies: { size: number[]; stopped: boolean }[] = [];
  const track: MediaStreamTrackLike = {
    id: "camera",
    getSettings: () => ({ width, height }),
    clone: () => {
      const copy = { size: [width, height], stopped: false };
      copies.push(copy);
      return {
        id: `copy-${String(copies.length)}`,
        getSettings: () => ({ width: copy.size[0], height: copy.size[1] }),
        applyConstraints: async (size) => {
          if (!stays) copy.size = [size.width, size.height];
        },
        stop: () => {
          copy.stopped = true;
        },
      };
    },
  };
  return { track, copies };
}
