import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import {
  mountInBrowser,
  must,
  unmountFromBrowser,
} from "../test/mountInBrowser";
import { TrackHeader } from "./TrackHeader";

afterEach(unmountFromBrowser);

it.each([-12, -60, 6])(
  "keeps the whole signed level of %s dB inside its field, with Mute and Solo beside it",
  async (level) => {
    await page.viewport(1280, 800);
    const host = await mountInBrowser(
      <TrackHeader
        id="maya"
        name="Maya Okafor"
        colorIndex={0}
        level={level}
        mute="off"
        solo={false}
        onSelect={() => {}}
        onMute={() => {}}
        onSolo={() => {}}
        onLevel={() => {}}
      />,
      "margin:var(--space-8);",
    );
    const controls = must(host, ".sys-track-controls");
    expect(controls.scrollWidth).toBeLessThanOrEqual(controls.clientWidth);
    const field = must(host, ".sys-scrub-box").getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(must(host, ".sys-scrub-value"));
    const text = range.getBoundingClientRect();
    expect(text.left).toBeGreaterThanOrEqual(field.left);
    expect(text.right).toBeLessThanOrEqual(field.right);
  },
);
