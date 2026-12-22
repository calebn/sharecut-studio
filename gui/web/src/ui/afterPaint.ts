/** A hidden tab draws no frames, so this timer runs the callback instead. */
const NO_FRAME_MS = 100;

/** Run `run` once, after the next frame has painted. Returns a cancel. */
export function afterPaint(run: () => void): () => void {
  let afterFrame: ReturnType<typeof setTimeout> | undefined;
  const cancel = () => {
    cancelAnimationFrame(frame);
    clearTimeout(afterFrame);
    clearTimeout(noFrame);
  };
  const fire = () => {
    cancel();
    run();
  };
  const frame = requestAnimationFrame(() => {
    afterFrame = setTimeout(fire, 0);
  });
  const noFrame = setTimeout(fire, NO_FRAME_MS);
  return cancel;
}
