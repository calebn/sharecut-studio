export type ScriptBarForm = "floating" | "dock";

export const DOCK_BAND_REM = 6;
export const DOCK_BAND_SHORT_REM = 12;
export const DOCK_BAND_HYSTERESIS_REM = 0.5;
export const DOCK_MIN_PX = 44;
export const DOCK_MAX_PX = 48;
export const STAGE_MIN_PX = 16;

export interface BandBoxes {
  readonly above: number;
  readonly below: number;
}

export function bandHeight({ above, below }: BandBoxes): number {
  return Math.max(0, below - above);
}

export function scriptBarForm(input: {
  readonly band: number;
  readonly rem: number;
  readonly was: ScriptBarForm;
  readonly shortFrame?: boolean;
}): ScriptBarForm {
  const limit = input.shortFrame ? DOCK_BAND_SHORT_REM : DOCK_BAND_REM;
  const need = limit * input.rem;
  const margin = DOCK_BAND_HYSTERESIS_REM * input.rem;
  if (input.was === "dock")
    return input.band >= need + margin ? "floating" : "dock";
  return input.band < need ? "dock" : "floating";
}

export function dockBlock(own: number): number {
  return Math.max(DOCK_MIN_PX, Math.min(own, DOCK_MAX_PX));
}

export function stageMargin(band: number, dock: number): number {
  return Math.max(0, Math.min(dock, band - STAGE_MIN_PX));
}
