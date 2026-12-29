import { cleanup, render } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import {
  BAR_STATES,
  drawn,
  hostBar,
  LEVELS,
  renderPlayer,
  resetPage,
  setLevel,
  settle,
  sweepBar,
} from "../test/playerBarLayout";
import { Player, type PlayerProps } from "./Player";

beforeEach(() => page.viewport(1400, 800));
afterEach(() => {
  resetPage();
  cleanup();
});

/** The app's phone Player: one Player, toggled by expand and collapse. */
function Toggling(props: PlayerProps) {
  const [form, setForm] = useState<PlayerProps["form"]>("bar");
  return (
    <Player
      {...props}
      form={form}
      onExpand={() => setForm("expanded")}
      onCollapse={() => setForm("bar")}
    />
  );
}

describe("Player bar under a coarse pointer", () => {
  it("keeps its controls apart, and gives up no more than it must", async () => {
    const found = await sweepBar();
    expect(found.problems.slice(0, 40)).toEqual([]);
    expect(found.squeezed.slice(0, 40)).toEqual([]);
    expect(found.needless.slice(0, 40)).toEqual([]);
  });

  it.each([true, false])(
    "keeps A and B touch sized and the chevron while words show (speed button %s)",
    async (withSpeed) => {
      const props = hostBar(withSpeed ? {} : { speed: undefined });
      const { host } = await renderPlayer(props, 1400);
      let words = 0;
      for (const level of LEVELS) {
        setLevel(host, level);
        if (drawn(host.querySelector(".sys-player-ab-word"))) {
          words += 1;
          expect(
            drawn(host.querySelector(".sys-player-hear-more")),
            `chevron at level ${level}`,
          ).toBe(true);
        }
        if (level > 8) continue;
        for (const button of host.querySelectorAll(".sys-player-ab button")) {
          const r = button.getBoundingClientRect();
          expect(r.width, `level ${level}`).toBeGreaterThanOrEqual(43.5);
          expect(r.height, `level ${level}`).toBeGreaterThanOrEqual(43.5);
        }
      }
      expect(words).toBeGreaterThan(0);
    },
  );

  it.each([360, 390])(
    "opens labelled Retry and Comment from the audio error badge at %i px and 200% text",
    async (width) => {
      await page.viewport(width, 900);
      document.documentElement.style.fontSize = "32px";
      const view = render(
        <Toggling {...hostBar({ speed: undefined, state: "error" })} />,
      );
      await settle();
      const button = (name: RegExp) =>
        view.getByRole("button", { name }) as HTMLButtonElement;
      const expand = () => button(/Audio error.*Expand player/);
      expect(drawn(expand().querySelector(".sys-player-error-mark"))).toBe(
        true,
      );
      await userEvent.click(expand());
      const collapse = button(/^Collapse player$/);
      expect(document.activeElement).toBe(collapse);
      for (const name of ["Retry", "Comment"]) {
        const el = button(new RegExp(`^${name}$`));
        expect(el.textContent?.trim()).toBe(name);
        expect(el.getBoundingClientRect().height).toBeGreaterThanOrEqual(88);
      }
      expect(drawn(view.getByText("Audio error", { exact: true }))).toBe(true);
      collapse.focus();
      await userEvent.keyboard("{Enter}");
      await expect.poll(() => document.activeElement).toBe(expand());
    },
  );

  it("reaches the pill ✕ targets at 800 px", async () => {
    const { host } = await renderPlayer(BAR_STATES.followsolomixstale, 800);
    for (const x of host.querySelectorAll(".sys-pill-x")) {
      if (getComputedStyle(x).display === "none") continue;
      const r = x.getBoundingClientRect();
      for (const [dx, dy] of [
        [20, 0],
        [-20, 0],
        [0, 20],
        [0, -20],
      ] as const) {
        const hit = document.elementFromPoint(
          r.left + r.width / 2 + dx,
          r.top + r.height / 2 + dy,
        );
        expect(x.contains(hit), `${x.ariaLabel} at ${dx},${dy}`).toBe(true);
      }
    }
  });
});
