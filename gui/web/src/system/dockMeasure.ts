export type DockMeasure = {
  width: number;
  chip: number;
  inspectable: boolean;
  nameNatural: number;
  pitch: number;
  rem: number;
};
export const UNMEASURED: DockMeasure = {
  width: 0,
  chip: 0,
  inspectable: false,
  nameNatural: 0,
  pitch: 0,
  rem: 0,
};

export const NAME_PADDING_REM = 0.5;
export const NAME_CUE_REM = 0.75;
const NAME_DOT_REM = 0.625;

export function readDockMeasure(start: HTMLElement): DockMeasure {
  let chip = 0;
  for (const child of Array.from(start.children))
    if (child.classList.contains("sys-scope"))
      chip += (child as HTMLElement).offsetWidth;
  const rem = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  const unit = Number.isFinite(rem) ? rem : 16;
  const button = start
    .closest(".sys-actions--dock")
    ?.querySelector(".sys-actions-dock-btn");
  const minimum = button
    ? Number.parseFloat(getComputedStyle(button).minInlineSize)
    : Number.NaN;
  const name = start.querySelector(".sys-actions-object-name");
  let nameNatural = 0;
  if (name) {
    const range = document.createRange();
    range.selectNodeContents(name);
    const text = Math.ceil(range.getBoundingClientRect().width);
    const dot = start.querySelector(".sys-actions-object-dot")
      ? NAME_DOT_REM
      : 0;
    if (text > 0) nameNatural = text + dot * unit;
  }
  return {
    width: start.clientWidth,
    chip,
    inspectable: start.querySelector("[data-inspectable]") !== null,
    nameNatural,
    pitch: Number.isFinite(minimum) && minimum > 0 ? minimum : 3 * unit,
    rem: unit,
  };
}
