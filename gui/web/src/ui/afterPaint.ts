/** A hidden tab draws no frames, so this timer runs the callback instead. */
const NO_FRAME_MS = 1000;
/** `click` covers assistive tech that sends no pointer events. */
const INPUT = ["pointerdown", "keydown", "click"] as const;

/**
 * Run `run` once, after the next frame has painted. A press or key that comes
 * first runs it in the window's capture phase, ahead of the target's handlers.
 */
export function afterPaint(run: () => void): void {
  let afterFrame: ReturnType<typeof setTimeout> | undefined;
  const fire = () => {
    cancelAnimationFrame(frame);
    clearTimeout(afterFrame);
    clearTimeout(noFrame);
    for (const type of INPUT) window.removeEventListener(type, fire, true);
    run();
  };
  const frame = requestAnimationFrame(() => {
    afterFrame = setTimeout(fire, 0);
  });
  const noFrame = setTimeout(fire, NO_FRAME_MS);
  for (const type of INPUT) window.addEventListener(type, fire, true);
}
