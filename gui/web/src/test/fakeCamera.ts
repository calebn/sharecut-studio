import type { MediaStreamTrackLike } from "../record/keeper/browserVideoCapture";

/**
 * A camera whose copies can be made smaller, unless it *stays* as it is or *hangs*.
 * While it is *muted* it gives no pictures.
 */
export function fakeCamera(
  width: number,
  height: number,
  flaws: { stays?: boolean; hangs?: boolean; muted?: boolean } = {},
) {
  const copies: { size: number[]; fps?: number; stopped: boolean }[] = [];
  const waiting = new Set<(event: { readonly timeStamp: number }) => void>();
  const track: MediaStreamTrackLike = {
    id: "camera",
    getSettings: () => ({ width, height }),
    clone: () => {
      const copy: (typeof copies)[number] = {
        size: [width, height],
        stopped: false,
      };
      copies.push(copy);
      return {
        id: `copy-${String(copies.length)}`,
        muted: flaws.muted,
        addEventListener: (_type, listener) => waiting.add(listener),
        getSettings: () => ({ width: copy.size[0], height: copy.size[1] }),
        applyConstraints: async (picture) => {
          if (flaws.hangs) await new Promise(() => undefined);
          if (flaws.stays) return;
          copy.size = [picture.width, picture.height];
          copy.fps = picture.frameRate;
        },
        stop: () => {
          copy.stopped = true;
        },
      };
    },
  };
  const unmute = () => {
    for (const tell of waiting) tell({ timeStamp: performance.now() });
    waiting.clear();
  };
  return { track, copies, flaws, unmute };
}
