import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { DawProvider } from "../state/store";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { TrackMix } from "./TrackMix";

afterEach(() => {
  cleanup();
  document.documentElement.style.fontSize = "";
});

const tracks = [
  sampleTrack({
    id: "mira",
    label: "Mira voice recorded at the studio, interview take two",
    fader_db: -60,
  }),
  sampleTrack({ id: "leo", label: "Leo", fader_db: 12 }),
];

for (const [width, rootPx] of [
  [320, 16],
  [360, 32],
] as const) {
  it(`keeps the Mix rows, readouts and 44 px controls inside ${width}px at ${rootPx}px text`, async () => {
    await page.viewport(width, 800);
    document.documentElement.style.fontSize = `${rootPx}px`;
    render(
      <DawProvider
        projectPath="/tmp/p.json"
        initialProject={minimalProject({ tracks })}
      >
        <TrackMix />
      </DawProvider>,
    );
    await document.fonts.ready;
    const mix = document.querySelector(".track-mix");
    if (!mix) throw new Error("no Mix");
    expect(mix.scrollWidth).toBeLessThanOrEqual(mix.clientWidth);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
    for (const control of mix.querySelectorAll(
      'button,input,[role="spinbutton"]',
    )) {
      const box = control.getBoundingClientRect();
      expect(box.width).toBeGreaterThanOrEqual(43.5);
      expect(box.height).toBeGreaterThanOrEqual(43.5);
    }
    const inside = (inner: Element, outer: Element) => {
      const a = inner.getBoundingClientRect();
      const b = outer.getBoundingClientRect();
      return a.left >= b.left - 0.5 && a.right <= b.right + 0.5;
    };
    const texts = mix.querySelectorAll(".sys-scrub-value, .sys-scrub-unit");
    expect(texts.length).toBeGreaterThanOrEqual(4);
    for (const text of texts) {
      expect(inside(text, text.closest('[role="spinbutton"]')!)).toBe(true);
    }
    const resets = mix.querySelectorAll(".sys-scrub-reset");
    expect(resets).toHaveLength(2);
    for (const reset of resets) {
      expect(inside(reset, reset.closest(".track-mix-row")!)).toBe(true);
    }
  });
}
