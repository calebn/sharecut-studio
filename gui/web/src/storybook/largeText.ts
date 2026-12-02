/** A story's `beforeEach`: the root text at `px` until the story ends. */
export const rootFontSize = (px: number) => () => {
  const root = document.documentElement;
  const before = root.style.fontSize;
  root.style.fontSize = `${px}px`;
  return () => {
    root.style.fontSize = before;
  };
};

/** A story's `beforeEach`: the root text at 32 px (200%) until the story ends. */
export const largeText = rootFontSize(32);
