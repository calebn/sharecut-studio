export type DockLayoutInput = {
  slot: number;
  chip: number;
  pitch: number;
  slack: number;
  rem: number;
  nameNatural: number;
  slots: readonly number[];
  moreAlways: boolean;
  lost: number;
  floorSlots: number;
};

export type DockLayout = { nameBox: number | null; capacity: number };

const NAME_MAX_REM = 6;
const NAME_MIN_REM = 2.5;
const NAME_MIN_CUE_REM = 3.5;
const NAME_FLOOR_REM = 2.75;

export function dockLayout({
  slot,
  chip,
  pitch,
  slack,
  rem,
  nameNatural,
  slots,
  moreAlways,
  lost,
  floorSlots,
}: DockLayoutInput): DockLayout {
  const room = slot - chip - slack;
  const count = (px: number) => Math.max(0, Math.floor(px / pitch));
  const floorButtons =
    slots.slice(0, floorSlots).reduce((total, cost) => total + cost, 0) +
    (slots.length > floorSlots || moreAlways ? 1 : 0);
  const budget = Math.min(NAME_MAX_REM * rem, room - floorButtons * pitch);
  const named = nameNatural > 0 && budget >= NAME_MIN_REM * rem;
  if (!named)
    return { nameBox: null, capacity: Math.max(0, count(room) - lost) };
  const box = Math.min(nameNatural, budget);
  const fitted = count(room - box);
  const further = fitted - floorButtons;
  if (lost <= further) return { nameBox: box, capacity: fitted - lost };
  return {
    nameBox: null,
    capacity: Math.max(0, floorButtons - (lost - further - 1)),
  };
}

export function cueNameBox(
  input: DockLayoutInput,
  bare: DockLayout,
  cueNatural: number,
  used: number,
): number | null {
  const room = input.slot - input.chip - input.slack;
  const spare = room - Math.min(used, bare.capacity) * input.pitch;
  if (spare < NAME_MIN_CUE_REM * input.rem) return null;
  const box = Math.min(
    Math.max(cueNatural, NAME_FLOOR_REM * input.rem),
    NAME_MAX_REM * input.rem,
    spare,
  );
  const clipped = bare.nameBox !== null && bare.nameBox < input.nameNatural;
  return box >= cueNatural || clipped ? box : null;
}
