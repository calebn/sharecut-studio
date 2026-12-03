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
  const box = named ? Math.min(nameNatural, budget) : 0;
  const fitted = count(room - box);
  if (!named) return { nameBox: null, capacity: Math.max(0, fitted - lost) };
  const further = fitted - floorButtons;
  if (lost <= further) return { nameBox: box, capacity: fitted - lost };
  return {
    nameBox: null,
    capacity: Math.max(0, floorButtons - (lost - further - 1)),
  };
}
