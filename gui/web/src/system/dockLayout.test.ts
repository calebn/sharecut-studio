import { describe, expect, it } from "vitest";
import { cueNameBox, type DockLayoutInput, dockLayout } from "./dockLayout";

type Selection = Pick<DockLayoutInput, "slots" | "moreAlways" | "nameNatural">;

const base = { chip: 0, pitch: 48, slack: 2, rem: 16, lost: 0, floorSlots: 2 };

const CLIP = { slots: [1, 1, 1, 1], moreAlways: true, nameNatural: 62 };
const TRACK = { slots: [1, 1, 1], moreAlways: true, nameNatural: 62 };
const LONG = { slots: [1, 1, 1], moreAlways: true, nameNatural: 141 };
const PENDING = { slots: [2, 1, 1], moreAlways: true, nameNatural: 70 };
const WORD = { slots: [1, 1, 1, 1], moreAlways: true, nameNatural: 38 };
const COMMENT = { slots: [1, 1], moreAlways: false, nameNatural: 62 };

describe("dockLayout", () => {
  const rows: [string, Selection, number, number | null, number][] = [
    ["a clip at 390", CLIP, 266, 62, 4],
    ["a clip at 360", CLIP, 252, 62, 3],
    ["a clip at 320", CLIP, 212, 62, 3],
    ["a track at 390", TRACK, 266, 62, 4],
    ["a track at 360", TRACK, 252, 62, 3],
    ["a track at 320", TRACK, 212, 62, 3],
    ["a long name at 390", LONG, 266, 96, 3],
    ["a long name at 360", LONG, 252, 96, 3],
    ["a long name at 320", LONG, 212, 66, 3],
    ["a pending edit with a primary at 390", PENDING, 218, null, 4],
    ["a pending edit with a primary at 360", PENDING, 204, null, 4],
    ["a pending edit with a primary at 320", PENDING, 164, null, 3],
    ["a pending edit with no place at 390", PENDING, 266, 70, 4],
    ["a pending edit with no place at 360", PENDING, 252, 58, 4],
    ["a pending edit with no place at 320", PENDING, 212, null, 4],
    ["a comment at 390", COMMENT, 218, 62, 3],
    ["a comment at 360", COMMENT, 204, 62, 2],
    ["a comment at 320", COMMENT, 164, 62, 2],
  ];
  it.each(rows)("%s", (_name, selection, slot, nameBox, capacity) => {
    expect(dockLayout({ ...base, ...selection, slot })).toEqual({
      nameBox,
      capacity,
    });
  });

  const words: [string, number, number | null, number][] = [
    ["a word at 390", 218, null, 3],
    ["a word at 360", 204, null, 3],
    ["a word at 320", 164, null, 2],
    ["a word with its measured slot at 390", 318, null, 5],
    ["a word with its measured slot at 360", 304, null, 5],
    ["a word with its measured slot at 320", 264, null, 4],
  ];
  it.each(words)(
    "%s, with its scope chip",
    (_name, slot, nameBox, capacity) => {
      expect(
        dockLayout({
          ...base,
          ...WORD,
          chip: slot > 218 ? 42 : 40,
          floorSlots: WORD.slots.length,
          slot,
        }),
      ).toEqual({
        nameBox,
        capacity,
      });
    },
  );

  it("hides a name that would get 39.9 px and shows one that gets 40", () => {
    const at = (slot: number) =>
      dockLayout({ ...base, ...CLIP, nameNatural: 60, slot });
    expect(at(185.9).nameBox).toBeNull();
    expect(at(186).nameBox).toBe(40);
  });

  it("scales the pitch and the caps with the root size", () => {
    expect(
      dockLayout({ ...base, ...CLIP, pitch: 72, rem: 24, slot: 266 }),
    ).toEqual({ nameBox: null, capacity: 3 });
    expect(
      dockLayout({
        ...base,
        ...CLIP,
        nameNatural: 200,
        pitch: 72,
        rem: 24,
        slot: 362,
      }),
    ).toEqual({ nameBox: 144, capacity: 3 });
  });

  it("shows a range's name only in the room all its verbs leave", () => {
    expect(
      dockLayout({
        ...base,
        slots: [1, 1, 1, 1],
        moreAlways: false,
        nameNatural: 38,
        chip: 50,
        slot: 318,
        floorSlots: 4,
      }),
    ).toEqual({ nameBox: 38, capacity: 4 });
  });

  it("draws no name box for an empty name", () => {
    expect(
      dockLayout({ ...base, ...CLIP, nameNatural: 0, slot: 266 }).nameBox,
    ).toBeNull();
  });

  it("gives up a further verb, then the name, then the floor", () => {
    const at = (lost: number) =>
      dockLayout({ ...base, ...CLIP, slot: 266, lost });
    expect(at(0)).toEqual({ nameBox: 62, capacity: 4 });
    expect(at(1)).toEqual({ nameBox: 62, capacity: 3 });
    expect(at(2)).toEqual({ nameBox: null, capacity: 3 });
    expect(at(3)).toEqual({ nameBox: null, capacity: 2 });
  });

  describe("cueNameBox", () => {
    const input = (slot: number, nameNatural: number): DockLayoutInput => ({
      ...base,
      ...CLIP,
      nameNatural,
      slot,
    });
    const cue = (slot: number, natural = 60) => {
      const layout = dockLayout(input(slot, natural - 4));
      return cueNameBox(input(slot, natural - 4), layout, natural, 99);
    };

    it("keeps the verbs the plain layout holds and gives the name what they leave", () => {
      expect(cue(210)).toBe(60);
      expect(cue(205)).toBe(60);
      expect(cue(203)).toBe(59);
      expect(cue(150)).toBeNull();
    });

    it("gives the name the slack before it shortens it", () => {
      const natural = 67;
      const layout = dockLayout(input(212, natural - 4));
      expect(layout.nameBox).toBe(63);
      expect(cueNameBox(input(212, natural - 4), layout, natural, 3)).toBe(67);
    });

    it("keeps the cue and shortens the name when the slot misses the cue's own width by a pixel", () => {
      const natural = 69;
      const layout = dockLayout(input(212, natural - 4));
      expect(cueNameBox(input(212, natural - 4), layout, natural, 3)).toBe(68);
    });

    it("drops the cue beside a clipped name only when under the cue minimum", () => {
      const natural = 80;
      const layout = dockLayout(input(200, natural - 4));
      expect(layout.nameBox).toBe(54);
      expect(
        cueNameBox(input(200, natural - 4), layout, natural, 99),
      ).toBeNull();
      const wide = dockLayout(input(226, natural - 4));
      expect(wide.nameBox).toBe(76);
      expect(cueNameBox(input(226, natural - 4), wide, natural, 99)).toBe(80);
    });

    it("gives a short name a 44 px box wherever the room is there", () => {
      const short = (slot: number) => {
        const layout = dockLayout(input(slot, 34));
        return cueNameBox(input(slot, 34), layout, 43, 99);
      };
      const first = Array.from({ length: 300 }, (_, i) => 100 + i).find(
        (slot) => short(slot) !== null,
      );
      expect(first).toBeDefined();
      expect(short(first ?? 0)).toBe(44);
      expect(short((first ?? 0) - 1)).toBeNull();
    });

    it("is stable from one width to the next", () => {
      let shown = 0;
      for (let slot = 150; slot <= 400; slot += 1)
        if (cue(slot) !== null) shown += 1;
      expect(shown).toBeGreaterThan(0);
      expect(cue(400)).not.toBeNull();
    });
  });
});
