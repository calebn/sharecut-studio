import { cleanup, render } from "@testing-library/react";
import { Player, type PlayerProps } from "../system/Player";
import { MAX_FIT_LEVEL } from "../system/useBarFit";
import "../styles/daw.css";

/** Fixtures and in-page measurements for the Player's layout browser tests. */

const noop = () => {};

const BASE: PlayerProps = {
  form: "bar",
  playing: false,
  time: "12:04.250",
  total: "52:10.000",
  duration: 3130,
  title: "Episode 14",
  chapters: [
    { title: "Cold open", time: "0:00", at: 0 },
    { title: "The long way round", time: "26:05", at: 0.5 },
  ],
  chapter: 0,
  onPlayPause: noop,
  onSkip: noop,
  onHearOriginal: noop,
  onComment: noop,
  onClearSolo: noop,
  onExpand: noop,
  onCollapse: noop,
  onRetry: noop,
  onUnfollow: noop,
};

export const FOLLOWING = {
  name: "Rosa",
  colorIndex: 1,
  detail: "in Pipeline (host-only) · auditioning FX",
};
const SOLO = {
  label: "Rosa",
  detail: "Solo Rosa. Other tracks are silent for you only.",
};
const STALE = { status: "Mix out of date" };
export const SPEED_REASON = "Following Rosa. Speed follows them.";

export const speed = (rate = 1, disabledReason?: string) => ({
  rate,
  next: 1.25,
  onCycle: noop,
  ...(disabledReason ? { disabledReason } : {}),
});

/** A host's bar as the app passes it: milliseconds, the cuts, a speed button and the hear menu. */
export const hostBar = (more: Partial<PlayerProps> = {}): PlayerProps => ({
  ...BASE,
  cuts: "−4 min 10 s",
  speed: speed(),
  hearMenu: { mode: "mix", onMode: noop },
  ...more,
});

const followErr = hostBar({ following: FOLLOWING, state: "error" });
const followMix = hostBar({ following: FOLLOWING, state: "mix-updating" });
export const BAR_STATES = {
  followcuts: hostBar({ following: FOLLOWING }),
  followerr: followErr,
  followerrstale: { ...followErr, ...STALE },
  followmix: followMix,
  followmixstale: { ...followMix, ...STALE },
  followsolomixstale: { ...followMix, ...STALE, solo: SOLO },
  ratemixstale: hostBar({
    speed: speed(2),
    state: "mix-updating",
    ...STALE,
  }),
  guesterr: {
    ...BASE,
    guest: true,
    following: FOLLOWING,
    state: "error" as const,
    ...STALE,
  },
  guesterrhours: {
    ...BASE,
    time: "00:12:04.250",
    total: "01:02:52.000",
    guest: true,
    state: "error" as const,
  },
  /** Everything long at once. */
  crowded: hostBar({
    following: { ...FOLLOWING, name: "Rosalind-Margaret" },
    solo: { ...SOLO, label: "Rosalind-Margaret" },
    state: "error",
    status: "Mix out of date: 3 edits are not in it yet",
    speed: speed(2),
    time: "00:12:04.250",
    total: "01:02:52.000",
    cuts: "−14 min 10 s",
  }),
} satisfies Record<string, PlayerProps>;

export function resetPage() {
  cleanup();
  const html = document.documentElement;
  html.style.fontSize = "";
  html.removeAttribute("data-frame-short");
  html.removeAttribute("data-shell");
  html.removeAttribute("dir");
}

export const frames = async (count = 3) => {
  for (let i = 0; i < count; i += 1)
    await new Promise((done) => requestAnimationFrame(done));
};

/** Waits for the bar to have fitted what it now holds. */
export async function settle() {
  await document.fonts.ready;
  await frames();
}

/** Renders a Player in a box `width` px wide (the bar's container) at `root` px text. The caller sizes the viewport to hold it. */
export async function renderPlayer(
  props: PlayerProps,
  width: number,
  root = 16,
) {
  document.documentElement.style.fontSize = `${root}px`;
  const view = render(
    <div style={{ inlineSize: width }}>
      <Player {...props} />
    </div>,
  );
  const box = view.container.firstElementChild as HTMLElement;
  const host = box.firstElementChild as HTMLElement;
  await settle();
  return {
    host,
    view,
    resize: async (next: number, nextRoot?: number) => {
      if (nextRoot) document.documentElement.style.fontSize = `${nextRoot}px`;
      box.style.inlineSize = `${next}px`;
      await settle();
    },
  };
}

/** Sets a fit level by hand, as `useBarFit` writes it. Call and measure in one task. */
export function setLevel(host: HTMLElement, level: number) {
  host.dataset.fit = String(level);
  host.dataset.fitAtLeast = Array.from({ length: level }, (_, i) => i + 1).join(
    " ",
  );
}

export const LEVELS = Array.from({ length: MAX_FIT_LEVEL + 1 }, (_, i) => i);

export const drawn = (el: Element | null | undefined) => {
  const r = el?.getBoundingClientRect();
  return !!r && r.width > 2 && r.height > 2;
};

/** The text assistive tech can reach: everything not removed or aria-hidden, drawn or not. */
export function spoken(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? "";
  if (!(node instanceof Element)) return "";
  const style = getComputedStyle(node);
  if (
    style.display === "none" ||
    style.visibility === "hidden" ||
    node.getAttribute("aria-hidden") === "true"
  )
    return "";
  return Array.from(node.childNodes).map(spoken).join("");
}

const KINDS: [string, string][] = [
  [".sys-player-time", "time"],
  [".sys-play", "play"],
  [".sys-player-ab", "A/B"],
  [".sys-player-hear-more", "hear options"],
  [".sys-player-comment", "comment"],
  [".sys-player-cuts", "cuts"],
  [".sys-player-following", "following"],
  [".sys-player-solo", "solo"],
  [".sys-player-mix", "updating mix"],
  [".sys-player-speed", "speed"],
  [".sys-pill--danger", "audio error"],
  [".sys-player-retry", "retry"],
  [".sys-player-status", "status"],
];

/**
 * `problems` are what a person would see go wrong; `squeezed` is a status text
 * cut short (allowed, but the fit avoids it); `kinds` are the controls drawn.
 */
export function measureBar(host: HTMLElement) {
  const bar = host.querySelector<HTMLElement>(":scope > .sys-player");
  if (!bar) throw new Error("Player did not render");
  const box = bar.getBoundingClientRect();
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const coarse = matchMedia("(pointer: coarse)").matches;
  const shown = (el: Element) => {
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  const kindOf = (el: Element): string => {
    if (el.matches(".sys-player-skip"))
      return el.getAttribute("aria-label")?.startsWith("Back")
        ? "skip back"
        : "skip forward";
    return KINDS.find(([selector]) => el.matches(selector))?.[1] ?? "?";
  };
  const reaches = (el: Element, dx: number, dy: number) => {
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(
      r.left + r.width / 2 + dx,
      r.top + r.height / 2 + dy,
    );
    return hit === el || el.contains(hit);
  };
  const controls = [
    ...bar.querySelectorAll(
      ".sys-player-time, .sys-player-skip, .sys-play, .sys-player-ab, .sys-player-hear-more, .sys-player-comment, .sys-player-left > .pill, .sys-player-left > .sys-player-speed, .sys-player-right > .pill, .sys-player-right > .sys-player-status, .sys-player-right > button",
    ),
  ].filter(shown);
  const problems: string[] = [];
  const squeezed: string[] = [];
  controls.forEach((control, i) => {
    const a = control.getBoundingClientRect();
    if (a.left < box.left - 0.5 || a.right > box.right + 0.5)
      problems.push(`${kindOf(control)} spills past the bar`);
    for (const other of controls.slice(i + 1)) {
      const b = other.getBoundingClientRect();
      const across = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const down = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (across > 0.5 && down > 0.5)
        problems.push(`${kindOf(control)} overlaps ${kindOf(other)}`);
    }
  });
  for (const pill of bar.querySelectorAll<HTMLElement>(".pill")) {
    const holder = pill.closest<HTMLElement>(".sys-player-status");
    if (
      holder &&
      !shown(holder) &&
      getComputedStyle(holder).position !== "absolute"
    )
      squeezed.push("status is squeezed to nothing");
    if (!shown(pill) || (holder && !shown(holder))) continue;
    const kind = kindOf(holder ?? pill);
    const icon = pill.querySelector("svg");
    if (icon && icon.getBoundingClientRect().width < 11.5)
      problems.push(`${kind} glyph is squeezed`);
    if (holder) {
      const room = holder.getBoundingClientRect();
      const own = pill.getBoundingClientRect();
      if (own.left < room.left - 0.5 || own.right > room.right + 0.5)
        squeezed.push(`${kind} runs past its room`);
    }
    for (const part of pill.querySelectorAll<HTMLElement>(
      ".sys-player-pill-text, .sys-player-pill-detail",
    )) {
      if (
        getComputedStyle(part).position === "absolute" ||
        part.scrollWidth <= part.clientWidth
      )
        continue;
      if (holder) squeezed.push(`${kind} text is cut short`);
      if (
        shown(part) &&
        part.scrollWidth > part.clientWidth + 1 &&
        getComputedStyle(part).textOverflow !== "ellipsis"
      )
        problems.push(`${kind} text is cut off without an ellipsis`);
    }
    const text = pill.querySelector(".sys-player-pill-text");
    if (text && !shown(text) && !pill.getAttribute("data-tip"))
      problems.push(`glyph-only ${kind} has no tooltip`);
    const stop = pill.querySelector<HTMLElement>(".sys-pill-x");
    if (stop && (coarse || box.width / rem <= 50)) {
      const r = stop.getBoundingClientRect();
      const half = Math.min((20 * rem) / 16, 21);
      const inside = Math.min(half, box.right - 1 - (r.left + r.width / 2));
      for (const [dx, dy] of [
        [inside, 0],
        [-half, 0],
        [0, half],
        [0, -half],
      ] as const)
        if (!reaches(stop, dx, dy))
          problems.push(`${kind} ✕ is not reachable at ${dx}, ${dy}`);
    }
  }
  // The Audio error pill, Retry and a guest's Comment stay above 14.5 rem.
  const solo = bar.querySelector(".sys-player-solo");
  const errorFloor = solo && shown(solo) ? 16 : 14.5;
  if (box.width / rem > 14.5) {
    for (const selector of [
      ".sys-pill--danger",
      ".sys-player-retry",
      ".sys-player-comment--guest",
    ]) {
      const el = bar.querySelector(selector);
      const kept =
        box.width / rem > errorFloor ||
        selector === ".sys-player-comment--guest";
      if (el && kept && !shown(el))
        problems.push(`${kindOf(el)} is not visible`);
      if (el && shown(el) && el.scrollWidth > el.clientWidth)
        problems.push(`${kindOf(el)} is clipped`);
    }
  }
  // Where A and B are not drawn the chevron is the bar's only hear menu.
  const hear = bar.querySelector(".sys-player-hear");
  const ab = bar.querySelector(".sys-player-ab");
  const more = bar.querySelector(".sys-player-hear-more");
  const touch = (44 * rem) / 16;
  if (hear && !(ab && shown(ab))) {
    if (!more || !shown(more)) problems.push("the hear menu has no trigger");
    else {
      const r = more.getBoundingClientRect();
      if (!reaches(more, 0, 0))
        problems.push("hear options is not what a tap at its centre reaches");
      const last = host.dataset.fit === String(MAX_FIT_LEVEL);
      if (
        coarse &&
        (r.width < (last ? 44 : touch) - 0.5 || r.height < touch - 0.5)
      )
        problems.push(`hear options is ${r.width} x ${r.height}`);
    }
  }
  if (
    coarse &&
    ab &&
    shown(ab) &&
    more &&
    getComputedStyle(more).display !== "none"
  ) {
    const r = more.getBoundingClientRect();
    if (r.width < touch - 0.5 || r.height < touch - 0.5)
      problems.push(`hear options is ${r.width} x ${r.height} beside A and B`);
  }
  const probe = document.body.appendChild(document.createElement("div"));
  probe.style.blockSize = "var(--player-height)";
  const token = probe.getBoundingClientRect().height;
  probe.remove();
  if (Math.abs(box.height - token) > 0.5)
    problems.push(`bar is ${box.height}, token is ${token}`);
  return {
    problems,
    squeezed,
    kinds: [...new Set(controls.map(kindOf))].sort(),
  };
}

/** Widths at and around where the bar gives things up, by text size. */
const SWEEP: [root: number, widths: number[]][] = [
  [16, [232, 360, 414, 641, 700, 801, 900, 961, 1180, 1400]],
  [24, [342, 360, 800, 1200]],
  [32, [456, 360, 800, 1200]],
];

/**
 * Every named state at every sweep width: nothing overlaps or is cut, and one
 * fit level less would show a problem, so the bar gave up nothing it could keep.
 */
export async function sweepBar() {
  const problems: string[] = [];
  const squeezed: string[] = [];
  const needless: string[] = [];
  let fitted = 0;
  for (const [name, props] of Object.entries(BAR_STATES)) {
    const { host, resize } = await renderPlayer(props, 1400);
    for (const [root, widths] of SWEEP) {
      for (const width of widths) {
        await resize(width, root);
        const where = `${name}, ${width} px at ${root} px text`;
        const fit = Number(host.dataset.fit);
        const found = measureBar(host);
        problems.push(...found.problems.map((p) => `${where}: ${p}`));
        squeezed.push(...found.squeezed.map((p) => `${where}: ${p}`));
        if (fit === 0) continue;
        fitted += 1;
        setLevel(host, fit - 1);
        const lower = measureBar(host);
        setLevel(host, fit);
        if (lower.problems.length + lower.squeezed.length === 0)
          needless.push(`${where}: fits at ${fit - 1}, was ${fit}`);
      }
    }
    resetPage();
  }
  return { problems, squeezed, needless, fitted };
}
