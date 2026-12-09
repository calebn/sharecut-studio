import { jumpLaneItem, nextLaneItem } from "../utils/laneFocusOrder";

export const LANE_ITEM = "button.clip-hit, button.pending-hit";

const LANE_ROW = ".lane-row[data-track-id]";

const ITEM_KINDS = [
  {
    owner: ".clip-block",
    item: "button.clip-hit",
    handles: [
      ".trim-handle.in",
      ".fade-corner.in",
      ".fade-corner.out",
      ".trim-handle.out",
    ],
  },
  {
    owner: ".pending-overlay",
    item: "button.pending-hit",
    handles: [".pending-handle.start", ".pending-handle.end"],
  },
] as const;

export function stopsOf(from: Element): HTMLElement[] {
  for (const kind of ITEM_KINDS) {
    const owner = from.closest(kind.owner);
    const item = owner?.querySelector<HTMLElement>(kind.item);
    if (owner && item) {
      const handles = kind.handles.flatMap((selector) => {
        const handle = owner.querySelector<HTMLElement>(selector);
        return handle ? [handle] : [];
      });
      return [item, ...handles];
    }
  }
  return [];
}

export function focusAdjacentStop(direction: 1 | -1): boolean {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement)) return false;
  const stops = stopsOf(active);
  const index = stops.indexOf(active);
  if (index < 0 || stops.length < 2) return false;
  stops[(index + direction + stops.length) % stops.length]?.focus();
  return true;
}

export function isTimelineItemFocused(): boolean {
  const active = document.activeElement;
  return active instanceof HTMLElement && stopsOf(active).length > 0;
}

export function focusLaneJump(direction: 1 | -1): boolean {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || !active.matches(LANE_ITEM))
    return false;
  const items = [
    ...(active.closest(".lane-row")?.querySelectorAll<HTMLElement>(LANE_ITEM) ??
      []),
  ].map((element, index) => ({ id: String(index), element }));
  const from = items.find((item) => item.element === active);
  const target = from ? jumpLaneItem(items, from.id, direction) : null;
  target?.element.focus();
  return target !== null;
}

let returnStop: { from: HTMLElement; to: HTMLElement } | null = null;

function numberAttr(element: HTMLElement, name: string): number | undefined {
  const value = element.getAttribute(name);
  return value === null ? undefined : Number(value);
}

export function focusAcrossLanes(direction: 1 | -1): boolean {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || !active.matches(LANE_ITEM))
    return false;
  const row = active.closest(LANE_ROW);
  if (!row?.parentElement) return false;
  const rows = [
    ...row.parentElement.querySelectorAll<HTMLElement>(`:scope > ${LANE_ROW}`),
  ];
  const laneIndex = rows.indexOf(row as HTMLElement);
  const back = returnStop;
  const adjacent = rows[laneIndex + direction];
  const target =
    back?.to === active &&
    back.from.isConnected &&
    adjacent?.contains(back.from)
      ? back.from
      : nearestAcrossLanes(rows, laneIndex, active, direction);
  if (!target) return false;
  target.focus();
  returnStop = { from: active, to: target };
  target.addEventListener(
    "focusout",
    () => {
      if (returnStop?.to === target) returnStop = null;
    },
    { once: true },
  );
  return true;
}

function nearestAcrossLanes(
  rows: readonly HTMLElement[],
  laneIndex: number,
  from: HTMLElement,
  direction: 1 | -1,
): HTMLElement | null {
  const lanes = rows.map((lane) =>
    [...lane.querySelectorAll<HTMLElement>(LANE_ITEM)].map(
      (element, index) => ({
        id: String(index),
        start: numberAttr(element, "data-lane-start") ?? 0,
        end: numberAttr(element, "data-lane-end"),
        element,
      }),
    ),
  );
  const id = lanes[laneIndex]?.find((item) => item.element === from)?.id;
  const found =
    id === undefined ? null : nextLaneItem(lanes, laneIndex, id, direction);
  return found?.item.element ?? null;
}
