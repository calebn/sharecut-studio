import type { ProgramGridLayout } from "../types/programSwitch";

/** Every grid, by camera count from 2 to 9. */
export const PROGRAM_GRIDS = [
  "split_2up",
  "grid_3up",
  "grid_4up",
  "grid_5up",
  "grid_6up",
  "grid_7up",
  "grid_8up",
  "grid_9up",
] as const satisfies readonly ProgramGridLayout[];

/** The grid that shows `count` cameras; null for one camera or too many. */
export const gridOf = (count: number): ProgramGridLayout | null =>
  PROGRAM_GRIDS[count - 2] ?? null;

export const gridSize = (layout: ProgramGridLayout): number =>
  PROGRAM_GRIDS.indexOf(layout) + 2;

export const isGrid = (layout: string | null): layout is ProgramGridLayout =>
  PROGRAM_GRIDS.some((grid) => grid === layout);

export const gridLabel = (layout: ProgramGridLayout): string =>
  `${String(gridSize(layout))}-up`;

/** The grids to offer: 2 to 4-up always, bigger ones once cameras can fill them. */
export const gridsFor = (cameraCount: number): readonly ProgramGridLayout[] =>
  PROGRAM_GRIDS.filter((grid) => gridSize(grid) <= Math.max(4, cameraCount));
