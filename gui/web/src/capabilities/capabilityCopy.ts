import { CAPABILITY_COPY, GUI_SURFACE_TO_CAPABILITY } from "./copy.generated";

export function capabilityTooltip(
  idOrGui: string,
  opts?: { pressed?: boolean },
): string {
  const id = CAPABILITY_COPY[idOrGui]
    ? idOrGui
    : GUI_SURFACE_TO_CAPABILITY[idOrGui];
  const row = id ? CAPABILITY_COPY[id] : undefined;
  if (!row) return idOrGui;
  if (opts?.pressed && row.tooltip_pressed) return row.tooltip_pressed;
  return row.tooltip ?? row.label;
}

export function capabilityLabel(idOrGui: string): string {
  const id = CAPABILITY_COPY[idOrGui]
    ? idOrGui
    : GUI_SURFACE_TO_CAPABILITY[idOrGui];
  const row = id ? CAPABILITY_COPY[id] : undefined;
  return row?.label ?? idOrGui;
}
