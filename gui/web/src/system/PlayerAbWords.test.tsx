import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AbAudition } from "./AbAudition";
import { Player, type PlayerProps } from "./Player";
import { findFitLevel, MAX_FIT_LEVEL } from "./useBarFit";

const base: PlayerProps = {
  form: "bar",
  playing: false,
  time: "12:04",
  total: "52:10",
  onPlayPause: () => undefined,
  onHearOriginal: () => undefined,
};

const fitAtLeast = (level: number) =>
  Array.from({ length: level }, (_, index) => index + 1).join(" ");

function atLevel(level: number) {
  const host = document.querySelector<HTMLElement>(".sys-player-host");
  if (!host) throw new Error("no host");
  host.dataset.fit = String(level);
  host.dataset.fitAtLeast = fitAtLeast(level);
}

describe("findFitLevel", () => {
  const levels = Array.from({ length: MAX_FIT_LEVEL + 1 }, (_, level) => level);

  it("runs to level 10", () => {
    expect(MAX_FIT_LEVEL).toBe(10);
  });

  it.each(levels)(
    "finds boundary %i from every start, in at most |start - boundary| + 3 probes",
    (boundary) => {
      for (const start of levels) {
        const probed: number[] = [];
        const found = findFitLevel((level) => {
          probed.push(level);
          return level >= boundary;
        }, start);
        expect(found, `from ${start}`).toBe(boundary);
        expect(probed.length, `from ${start}`).toBeLessThanOrEqual(
          Math.abs(start - boundary) + 3,
        );
      }
    },
  );

  it("returns the last level when nothing fits, probing each level above the start once", () => {
    const probed: number[] = [];
    const found = findFitLevel((level) => {
      probed.push(level);
      return false;
    }, 7);
    expect(found).toBe(MAX_FIT_LEVEL);
    expect(probed).toEqual([0, 7, 8, 9]);
  });

  it.each(levels)(
    "finds the lowest level of the non-monotone fit vector 10000011111 from start %i",
    (start) => {
      const vector = [1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1];
      expect(findFitLevel((level) => vector[level] === 1, start)).toBe(0);
    },
  );

  it.each(levels)(
    "finds the lowest level of the non-monotone vector 00100011111 from start %i, at a level that fits",
    (start) => {
      const vector = [0, 0, 1, 0, 0, 0, 1, 1, 1, 1, 1];
      const found = findFitLevel((level) => vector[level] === 1, start);
      expect(vector[found]).toBe(1);
      expect(found).toBeLessThanOrEqual(Math.max(start, 6));
    },
  );

  it("probes one level, level 0, when the bar fits as it is", () => {
    const probed: number[] = [];
    findFitLevel((level) => {
      probed.push(level);
      return true;
    }, 9);
    expect(probed).toEqual([0]);
  });

  it("probes one level when the settled level still fits and the one below does not", () => {
    const probed: number[] = [];
    findFitLevel((level) => {
      probed.push(level);
      return level >= 4;
    }, 4);
    expect(probed).toEqual([0, 4, 3]);
  });
});

describe("the Player's A and B names", () => {
  it.each([0, 1, 4, 5])(
    "names the buttons exactly Original and Edited at level %i",
    (level) => {
      render(<Player {...base} />);
      atLevel(level);
      expect(screen.getByRole("button", { name: "Original" })).toBeVisible();
      expect(screen.getByRole("button", { name: "Edited" })).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Original" }),
      ).toHaveAccessibleName("Original");
      expect(
        screen.getByRole("button", { name: "Edited" }),
      ).toHaveAccessibleName("Edited");
    },
  );

  it("names them A Original and B Edited at level 6, starting with the letter shown", () => {
    render(<Player {...base} />);
    atLevel(6);
    const a = screen.getByRole("button", { name: "A Original" });
    const b = screen.getByRole("button", { name: "B Edited" });
    expect(a).toHaveAccessibleName("A Original");
    expect(b).toHaveAccessibleName("B Edited");
    const letter = a.querySelector(".sys-player-ab-letter");
    expect(letter).toBeVisible();
    expect(letter).not.toHaveAttribute("aria-hidden");
    expect(a.textContent?.trim().startsWith(letter?.textContent ?? "?")).toBe(
      true,
    );
  });

  it("keeps the word in the name at level 6 without display none, so it is clipped and not removed", () => {
    render(<Player {...base} />);
    atLevel(6);
    const word = document.querySelector(".sys-player-ab-word");
    expect(word).not.toBeNull();
    const style = getComputedStyle(word as Element);
    expect(style.display).not.toBe("none");
    expect(style.position).toBe("absolute");
    expect(style.clipPath).toBe("inset(50%)");
  });

  it("hides the letter at levels 0 to 5", () => {
    render(<Player {...base} />);
    for (let level = 0; level <= 5; level += 1) {
      atLevel(level);
      for (const letter of document.querySelectorAll(".sys-player-ab-letter"))
        expect(getComputedStyle(letter).display, `level ${level}`).toBe("none");
    }
  });

  it("shows words in the expanded Player, which has no fit level", () => {
    render(<Player {...base} form="expanded" />);
    expect(screen.getByRole("button", { name: "Original" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Edited" })).toBeVisible();
  });

  it("leaves the decision card's A and B alone", () => {
    render(
      <AbAudition
        side="B"
        change={{ start: 10, end: 12 }}
        onSelect={() => undefined}
      />,
    );
    expect(screen.getByRole("button", { name: "A" })).toBeVisible();
    expect(screen.getByRole("button", { name: "B" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /Original|Edited/ }),
    ).toBeNull();
  });
});

describe("the Player's key hints", () => {
  it("advertises no key when none is given", () => {
    render(<Player {...base} />);
    for (const name of ["Original", "Edited"]) {
      const button = screen.getByRole("button", { name });
      expect(button).not.toHaveAttribute("aria-keyshortcuts");
      expect(button.getAttribute("title")).not.toMatch(/\(.\)/);
    }
    expect(screen.getByRole("button", { name: "Original" })).toHaveAttribute(
      "title",
      "Hear the original",
    );
    expect(screen.getByRole("button", { name: "Edited" })).toHaveAttribute(
      "title",
      "Hear the edit",
    );
  });

  it("advertises only the key it is given, in the title and aria-keyshortcuts", () => {
    render(<Player {...base} abKeys={{ a: "A" }} />);
    const original = screen.getByRole("button", { name: "Original" });
    const edited = screen.getByRole("button", { name: "Edited" });
    expect(original).toHaveAttribute("aria-keyshortcuts", "A");
    expect(original).toHaveAttribute("title", "Hear the original (A)");
    expect(edited).not.toHaveAttribute("aria-keyshortcuts");
    expect(edited).toHaveAttribute("title", "Hear the edit");
  });

  it("advertises both keys when both are given, with the mode in B's title", () => {
    render(
      <Player
        {...base}
        abKeys={{ a: "A", b: "B" }}
        hearMenu={{ mode: "mix", onMode: () => undefined }}
      />,
    );
    expect(screen.getByRole("button", { name: "Edited" })).toHaveAttribute(
      "aria-keyshortcuts",
      "B",
    );
    expect(screen.getByRole("button", { name: "Edited" })).toHaveAttribute(
      "title",
      expect.stringMatching(/^Hear the edit — .+ \(B\)$/),
    );
  });
});
