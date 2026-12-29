import { afterEach, expect, it } from "vitest";
import { cdp, page } from "vitest/browser";
import { centreOf, realMouse } from "../test/cdpPointer";
import {
  mountInBrowser,
  must,
  unmountFromBrowser,
} from "../test/mountInBrowser";
import { LiveScriptPane } from "../test/scriptPaneHost";
import type { ScriptPaneProps } from "./ScriptPane";
import { longScript, RTL_TURNS, SCRIPT_TURNS } from "./scriptFixtures";

const mouse = realMouse(cdp);

afterEach(async () => {
  unmountFromBrowser();
  document.documentElement.removeAttribute("data-theme");
  await cdp().send("Emulation.setEmulatedMedia", { features: [] });
});

const show = async (props: Partial<ScriptPaneProps> = {}) => {
  await page.viewport(1280, 800);
  return mountInBrowser(
    <LiveScriptPane turns={SCRIPT_TURNS} {...props} />,
    "inline-size:640px;block-size:420px;margin:var(--space-8);",
  );
};

const selectedWords = () =>
  [...document.querySelectorAll(".sys-script-word[data-selected]")].map(
    (el) => el.textContent,
  );
const stop = (index: number) => must(document, `[data-stop="${index}"]`);

it("selects with a real mouse drag across turns, without a native selection, and keeps it when let go outside the pane", async () => {
  const host = await show();
  const from = centreOf(stop(18));
  const to = centreOf(stop(22));
  await mouse.down(from);
  await mouse.drag(from, to);
  await mouse.up(to);
  await expect
    .poll(selectedWords)
    .toEqual(["large", "one.", "Thanks", "for", "having"]);
  expect(window.getSelection()?.toString()).toBe("");
  const body = getComputedStyle(must(host, ".sys-script-body"));
  expect([body.userSelect, body.touchAction]).toEqual(["none", "manipulation"]);

  const start = centreOf(stop(12));
  const outside = { x: 2, y: 2 };
  await mouse.down(start);
  await mouse.drag(start, outside);
  await mouse.up(outside);
  await expect.poll(() => selectedWords().length).toBeGreaterThan(1);
  expect(selectedWords()).toContain("small");
  expect(host.querySelector("[data-selecting]")).toBeNull();
});

it("scrolls under a drag held at the bottom edge and keeps selecting", async () => {
  const host = await show({ turns: longScript(60) });
  const body = must(host, ".sys-script-body");
  const from = centreOf(stop(30));
  const edge = { x: from.x, y: body.getBoundingClientRect().bottom - 8 };
  await mouse.down(from);
  await mouse.drag(from, edge);
  await expect.poll(() => body.scrollTop).toBeGreaterThan(80);
  await mouse.up(edge);
  expect(selectedWords().length).toBeGreaterThan(30);
});

it("puts the grips on the ends of the selected words, and a knob drag moves an end by word", async () => {
  const host = await show({
    selection: { kind: "words", anchor: 12, head: 14 },
  });
  const end = must(host, ".sys-handle[data-edge=end]");
  const startBox = must(
    host,
    ".sys-handle[data-edge=start]",
  ).getBoundingClientRect();
  const first = stop(12).getBoundingClientRect();
  const endBox = end.getBoundingClientRect();
  expect(Math.abs(startBox.x + startBox.width / 2 - first.x)).toBeLessThan(2.5);
  expect(
    Math.abs(
      endBox.x + endBox.width / 2 - stop(14).getBoundingClientRect().right,
    ),
  ).toBeLessThan(2.5);
  expect(Math.abs(startBox.y - first.y)).toBeLessThanOrEqual(3);

  const knob = centreOf(must(end, ".sys-handle-knob"));
  const target = stop(15).getBoundingClientRect();
  // The grip reports its caret, not the pointer: keep the grab's offset below it.
  const to = {
    x: target.right - 2,
    y: target.y + target.height / 2 + (knob.y - centreOf(end).y),
  };
  await mouse.down(knob);
  await mouse.drag(knob, to);
  await mouse.up(to);
  await expect.poll(selectedWords).toEqual(["small", "room", "can", "sound"]);
});

it("selects a right-to-left turn in reading order, with the start grip at its first word's right edge", async () => {
  const host = await show({ turns: RTL_TURNS });
  const first = centreOf(stop(7));
  const last = centreOf(stop(10));
  expect(last.x).toBeLessThan(first.x);
  await mouse.down(first);
  await mouse.drag(first, last);
  await mouse.up(last);
  await expect
    .poll(selectedWords)
    .toEqual(["לכולם", "ברוכים", "הבאים", "להקלטה"]);
  const grip = centreOf(must(host, ".sys-handle[data-edge=start]"));
  expect(
    Math.abs(grip.x - stop(7).getBoundingClientRect().right),
  ).toBeLessThanOrEqual(2);
});

it("keeps selected words visible in forced colors and in the dark theme", async () => {
  await show({ selection: { kind: "words", anchor: 12, head: 12 } });
  await cdp().send("Emulation.setEmulatedMedia", {
    features: [{ name: "forced-colors", value: "active" }],
  });
  const forced = getComputedStyle(stop(12));
  expect(forced.outlineStyle).not.toBe("none");
  expect(forced.outlineWidth).not.toBe("0px");
  await cdp().send("Emulation.setEmulatedMedia", { features: [] });
  document.documentElement.setAttribute("data-theme", "dark");
  expect(getComputedStyle(stop(12)).backgroundColor).not.toBe(
    getComputedStyle(stop(13)).backgroundColor,
  );
});
