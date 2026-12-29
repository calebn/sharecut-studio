import { afterEach, expect, it } from "vitest";
import { cdp, page } from "vitest/browser";
import { centreOf, realFinger } from "../test/cdpPointer";
import {
  mountInBrowser,
  must,
  unmountFromBrowser,
} from "../test/mountInBrowser";
import { LiveScriptPane } from "../test/scriptPaneHost";
import type { ScriptPaneProps } from "./ScriptPane";
import {
  CUT,
  cutMark,
  longScript,
  patchWords,
  SCRIPT_TURNS,
  spanPatch,
  suggestedMark,
} from "./scriptFixtures";

const finger = realFinger(cdp);

afterEach(unmountFromBrowser);

async function show(props: Partial<ScriptPaneProps> = {}) {
  await page.viewport(390, 844);
  const host = await mountInBrowser(
    <LiveScriptPane turns={SCRIPT_TURNS} layout="phone" {...props} />,
    "inline-size:360px;block-size:560px;",
  );
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  return host;
}

const selectedWords = () =>
  [...document.querySelectorAll(".sys-script-word[data-selected]")].map(
    (el) => el.textContent,
  );
const stop = (index: number) => must(document, `[data-stop="${index}"]`);
const button = (name: string) => must(document, `button[aria-label="${name}"]`);
const word = (text: string) => {
  const found = [...document.querySelectorAll(".sys-script-word")].find(
    (el) => el.textContent === text,
  );
  if (!found) throw new Error(`No word ${text}`);
  return found;
};
/** Whether the button under each offset from `target`'s centre is `target`. */
const hits = (
  target: Element,
  offsets: readonly (readonly [number, number])[],
) => {
  const { x, y } = centreOf(target);
  return offsets.map(
    ([dx, dy]) =>
      document.elementFromPoint(x + dx, y + dy)?.closest("button") === target,
  );
};
const CORNERS = [
  [-19, -19],
  [19, -19],
  [-19, 19],
  [19, 19],
] as const;

it("scrolls on a swipe and selects nothing", async () => {
  const host = await show({ turns: longScript(60) });
  const body = must(host, ".sys-script-body");
  const from = centreOf(stop(30));
  await finger.down(from);
  await finger.drag(from, { x: from.x, y: from.y - 160 }, 10);
  await finger.up();
  await expect.poll(() => body.scrollTop).toBeGreaterThan(40);
  expect(selectedWords()).toEqual([]);
  expect(host.querySelector(".sys-handle")).toBeNull();
});

it("selects on a long press that drifted, extends by dragging without scrolling, then shows the grips", async () => {
  const host = await show({ turns: longScript(60) });
  const body = must(host, ".sys-script-body");
  const from = centreOf(stop(30));
  const drifted = { x: from.x, y: from.y + 8 };
  await finger.down(from);
  await finger.drag(from, drifted, 8);
  await expect.poll(() => stop(30).hasAttribute("data-selected")).toBe(true);
  await finger.drag(drifted, centreOf(stop(52)), 10);
  await finger.up();
  await expect.poll(() => selectedWords().length).toBe(23);
  expect(body.scrollTop).toBe(0);
  expect(host.querySelectorAll(".sys-handle")).toHaveLength(2);
});

const SELECTED = { kind: "words", anchor: 12, head: 14 } as const;

it("lets each grip reach only toward its knob, so the words on its line keep their taps", async () => {
  const host = await show({ selection: SELECTED });
  for (const edge of ["end", "start"] as const) {
    const grip = must(host, `.sys-handle[data-edge=${edge}]`);
    const box = grip.getBoundingClientRect();
    const x = box.x + box.width / 2;
    const toward = edge === "end" ? 1 : -1;
    const from = edge === "end" ? box.bottom : box.top;
    const isGrip = (px: number, py: number) =>
      document.elementFromPoint(px, py)?.closest(".sys-handle") === grip;
    expect(box.width).toBe(44);
    for (const dx of [-20, 0, 20]) {
      expect(isGrip(x + dx, box.y + box.height / 2), edge).toBe(false);
    }
    for (const d of [8, 22, 40]) {
      expect(isGrip(x, from + toward * d), edge).toBe(true);
    }
    expect(isGrip(x, from + toward * 50), edge).toBe(false);
    expect(isGrip(x, from - toward * 12), edge).toBe(false);
  }
  const end = centreOf(must(host, ".sys-handle[data-edge=end]"));
  const beside = { x: end.x + 20, y: end.y };
  const under = document
    .elementFromPoint(beside.x, beside.y)
    ?.closest("button");
  expect(under).toBeTruthy();
  await finger.tap(beside);
  await expect.poll(() => document.activeElement).toBe(under);
});

it("takes a touch anywhere on the end knob, and a touch drag from it moves the end", async () => {
  const host = await show({ selection: SELECTED });
  const downs: string[] = [];
  const log = (event: Event) =>
    downs.push((event.target as HTMLElement).className);
  const knob = must(
    host,
    ".sys-handle[data-edge=end] .sys-handle-knob",
  ).getBoundingClientRect();
  document.addEventListener("pointerdown", log, true);
  for (const fraction of [0.05, 0.95]) {
    await finger.tap({
      x: knob.x + knob.width / 2,
      y: knob.y + knob.height * fraction,
    });
  }
  document.removeEventListener("pointerdown", log, true);
  expect(downs).toHaveLength(2);
  for (const down of downs) expect(down).toMatch(/sys-handle/);

  // A tap the grip passed on may have cleared the selection: start again.
  const again = await show({ selection: SELECTED });
  const grip = must(again, ".sys-handle[data-edge=end]");
  const from = centreOf(must(grip, ".sys-handle-knob"));
  const target = stop(15).getBoundingClientRect();
  const to = {
    x: target.right - 2,
    y: target.y + target.height / 2 + (from.y - centreOf(grip).y),
  };
  await finger.down(from);
  await finger.drag(from, to);
  await finger.up();
  await expect.poll(selectedWords).toEqual(["small", "room", "can", "sound"]);
});

it("gives a cut pill a 44 px region that selects it, and leaves words and suggested runs their own line", async () => {
  await show({
    turns: patchWords(SCRIPT_TURNS, {
      ...spanPatch(46, 48, { mark: CUT }),
      ...spanPatch(28, 28, { mark: cutMark("cut-2", 0.3) }),
      ...spanPatch(31, 31, { mark: suggestedMark("sugg-1") }),
    }),
  });
  const pill = button("Cut, 0.3 s removed");
  pill.scrollIntoView({ block: "center" });
  expect(pill.getBoundingClientRect().height).toBeLessThan(24);
  expect(pill.getBoundingClientRect().width).toBeGreaterThanOrEqual(44);
  expect(
    hits(pill, [
      [0, -21],
      [0, 21],
      [0, -26],
      [0, 26],
    ]),
  ).toEqual([true, true, false, false]);
  const at = centreOf(pill);
  await finger.tap({ x: at.x, y: at.y + 18 });
  await expect.poll(() => pill.getAttribute("aria-pressed")).toBe("true");

  const run = must(document, '.sys-script-run[aria-label^="Suggested cut: "]');
  const welcome = word("Welcome");
  for (const line of [welcome, run]) {
    line.scrollIntoView({ block: "center" });
    expect(
      hits(line, [
        [0, -9],
        [0, 9],
      ]),
    ).toEqual([true, true]);
  }
  welcome.scrollIntoView({ block: "center" });
  expect(
    hits(welcome, [
      [0, -30],
      [0, 30],
    ]),
  ).toEqual([false, false]);
});

it("keeps the header buttons, Back to playhead, the speaker and the time 44 px and hit-testable all over", async () => {
  const host = await show({
    playing: 8,
    following: false,
    onSeekTurn: () => {},
    onSpeaker: () => {},
    onFind: () => {},
    onShowCutTextChange: () => {},
    onFollowChange: () => {},
    onBackToPlayhead: () => {},
  });
  const back = [...host.querySelectorAll("button")].find(
    (el) => el.textContent === "Back to playhead",
  );
  if (!back) throw new Error("No Back to playhead");
  for (const target of [
    button("Find in transcript"),
    button("Show cut text"),
    button("Follow the playhead"),
    back,
  ]) {
    const box = target.getBoundingClientRect();
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(hits(target, CORNERS)).toEqual([true, true, true, true]);
  }
  for (const target of [
    button("Anneke de Vries, change speaker"),
    button("Go to 12:19"),
  ]) {
    target.scrollIntoView({ block: "center" });
    const box = target.getBoundingClientRect();
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect(box.height).toBeGreaterThanOrEqual(44);
    const x = box.width / 2 - 3;
    const y = box.height / 2 - 3;
    expect(
      hits(target, [
        [-x, -y],
        [x, -y],
        [-x, y],
        [x, y],
      ]),
    ).toEqual([true, true, true, true]);
  }
});
