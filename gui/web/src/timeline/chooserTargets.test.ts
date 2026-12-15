import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { KIND_NAMES } from "../stages/edit/chooserKinds";
import { useDawStore } from "../state/dawStore";
import { first } from "../test/at";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { chooserTargetsOf } from "./chooserTargets";
import type { HitCandidate } from "./hitCandidates";
import { hitTargetProps, type ResolvedHit } from "./hitTargets";
import { HIT_KIND_NAMES, HIT_KINDS, type HitKind } from "./inputContract";

const fixtures: Element[] = [];

function element(attrs: Record<string, string>, trackId?: string): Element {
  const el = document.createElement("button");
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (trackId) {
    const row = document.createElement("div");
    row.className = "lane-row";
    row.dataset.trackId = trackId;
    row.append(el);
    document.body.append(row);
    fixtures.push(row);
  } else {
    document.body.append(el);
    fixtures.push(el);
  }
  return el;
}

function hit(
  kind: HitKind,
  opts: {
    x?: number;
    time?: number;
    selected?: boolean;
    detail?: string;
    track?: string;
  } = {},
): ResolvedHit {
  return {
    element: element(
      hitTargetProps(kind, `${kind}-id`, opts.time ?? 3, {
        detail: opts.detail,
      }),
      opts.track,
    ),
    candidate: {
      kind,
      id: `${kind}-id`,
      x: opts.x ?? 100,
      y: 112,
      distance: 1,
      priority: HIT_KINDS[kind].priority,
      selected: opts.selected ?? false,
    } satisfies HitCandidate,
  };
}

beforeEach(() => {
  useDawStore.setState({
    project: minimalProject({
      tracks: [
        sampleTrack({ id: "a", role: "host" }),
        sampleTrack({ id: "b", role: "guest" }),
        sampleTrack({ id: "m", role: "music" }),
      ],
    }),
  });
});

afterEach(() => {
  for (const el of fixtures.splice(0)) el.remove();
});

describe("chooserTargetsOf", () => {
  it("names each edge kind as its hit kind's label", () => {
    const pairs = [
      ["trim-in", "trim-start"],
      ["trim-out", "trim-end"],
      ["fade-in", "fade-in"],
      ["fade-out", "fade-out"],
    ] as const;
    for (const [hitKind, chooserKind] of pairs) {
      expect(KIND_NAMES[chooserKind]).toBe(HIT_KINDS[hitKind].label);
    }
  });

  it("maps every hit kind to a chooser kind", () => {
    for (const kind of HIT_KIND_NAMES) {
      const target = first(chooserTargetsOf([hit(kind)]));
      expect(target.kind, kind).toBeTruthy();
    }
    const kinds = Object.fromEntries(
      HIT_KIND_NAMES.map((kind) => [
        kind,
        first(chooserTargetsOf([hit(kind)])).kind,
      ]),
    );
    expect(kinds).toMatchObject({
      clip: "clip",
      "trim-in": "trim-start",
      "trim-out": "trim-end",
      "fade-in": "fade-in",
      "fade-out": "fade-out",
      roll: "seam",
      "applied-mute": "applied-mute",
      "pending-start": "suggestion",
      "pending-flag": "suggestion",
      "bleed-attenuation": "suggestion",
      comment: "comment",
      "envelope-point": "envelope-point",
      chapter: "chapter",
      "social-clip": "social-clip",
    });
  });

  it("orders the kept targets left to right by x, ties by priority, and ids by hit index", () => {
    const targets = chooserTargetsOf([
      hit("trim-in", { x: 204 }),
      hit("envelope-point", { x: 200, detail: "0.80" }),
      hit("roll", { x: 204 }),
    ]);
    expect(targets.map((t) => t.id)).toEqual(["1", "2", "0"]);
  });

  it("keeps stable preference order when first-page positions and priorities coincide", () => {
    const hits = Array.from({ length: 6 }, (_, i) =>
      hit("clip", { x: 100, time: i + 1, selected: i === 2 }),
    );
    const targets = chooserTargetsOf(hits);
    expect(targets.map(({ id }) => id)).toEqual(["2", "0", "1", "3", "4", "5"]);
    expect(targets.map(({ label }) => label)).toEqual([
      "00:03.000, selected",
      "00:01.000",
      "00:02.000",
      "00:04.000",
      "00:05.000",
      "00:06.000",
    ]);
  });

  it("has no targets for an empty hit snapshot", () => {
    expect(chooserTargetsOf([])).toEqual([]);
  });

  it("labels each target by its name and time, leaving out a name that repeats its kind", () => {
    const labels = (...hits: ResolvedHit[]) =>
      chooserTargetsOf(hits).map((t) => t.label);
    expect(labels(hit("trim-in", { time: 3 }))).toEqual([
      "Trim start at 00:03.000",
    ]);
    expect(labels(hit("fade-out", { time: 3 }))).toEqual([
      "Fade out at 00:03.000",
    ]);
    expect(labels(hit("clip", { time: 3 }))).toEqual(["00:03.000"]);
    expect(labels(hit("chapter", { time: 5 }))).toEqual(["00:05.000"]);
    expect(labels(hit("social-clip", { time: 12 }))).toEqual(["00:12.000"]);
    expect(labels(hit("roll", { time: 10 }))).toEqual(["00:10.000"]);
    expect(labels(hit("applied-mute", { time: 10 }))).toEqual(["00:10.000"]);
    expect(labels(hit("bleed-attenuation", { time: 10 }))).toEqual([
      "Automatic audio reduction at 00:10.000",
    ]);
    expect(labels(hit("comment", { time: 10, detail: "Ada" }))).toEqual([
      "Ada at 00:10.000",
    ]);
    expect(labels(hit("comment", { time: 10 }))).toEqual(["00:10.000"]);
    expect(labels(hit("envelope-point", { time: 10, detail: "0.80" }))).toEqual(
      ["0.80× at 00:10.000"],
    );
  });

  it("cuts a long author name so the time stays last", () => {
    const target = first(
      chooserTargetsOf([
        hit("comment", { time: 5, detail: "Ada Lovelace-Smithson the Third" }),
      ]),
    );
    expect(target.label).toBe("Ada Lovelace-Sm… at 00:05.000");
  });

  it("says which target is selected in its label", () => {
    const targets = chooserTargetsOf([
      hit("trim-in", { selected: true, x: 10 }),
      hit("fade-in", { x: 20 }),
    ]);
    expect(targets.map((t) => t.label)).toEqual([
      "Trim start at 00:03.000, selected",
      "Fade in at 00:03.000",
    ]);
  });

  it("flags the selected target for the chip's mark and no other", () => {
    const targets = chooserTargetsOf([
      hit("trim-in", { selected: true, x: 10 }),
      hit("fade-in", { x: 20 }),
    ]);
    expect(targets.map((t) => Boolean(t.selected))).toEqual([true, false]);
  });

  it("rings a target in its track's colour and a marker-lane target in colour 0", () => {
    const targets = chooserTargetsOf([
      hit("trim-in", { x: 1, track: "a" }),
      hit("trim-out", { x: 2, track: "b" }),
      hit("fade-in", { x: 3, track: "m" }),
      hit("chapter", { x: 4 }),
    ]);
    expect(targets.map((t) => t.trackColorIndex)).toEqual([0, 1, 4, 0]);
  });

  it("returns every hit including the overflow", () => {
    const hits = Array.from({ length: 7 }, (_, i) =>
      hit(i % 2 ? "trim-in" : "trim-out", { x: 100 - i }),
    );
    const targets = chooserTargetsOf(hits);
    expect(targets).toHaveLength(7);
    expect(new Set(targets.map((t) => t.id)).size).toBe(7);
  });

  it("keeps selected target on initial page, even as the second of its kind", () => {
    const hits = [
      hit("envelope-point", { x: 10, detail: "1.00" }),
      hit("roll", { x: 20 }),
      hit("pending-start", { x: 30 }),
      hit("comment", { x: 40 }),
      hit("chapter", { x: 50 }),
      hit("social-clip", { x: 60 }),
      hit("envelope-point", { x: 70, detail: "0.80", selected: true }),
    ];
    const targets = chooserTargetsOf(hits);
    expect(targets.slice(0, 4).map((t) => t.id)).toEqual(["0", "1", "2", "6"]);
    expect(targets.slice(4).map((t) => t.id)).toEqual(["3", "4", "5"]);
  });

  it("keeps a distinct kind that ranks beyond five hits of one kind", () => {
    const hits = [
      ...Array.from({ length: 5 }, (_, i) => hit("trim-in", { x: i * 10 })),
      hit("roll", { x: 100 }),
    ];
    const targets = chooserTargetsOf(hits);
    expect(targets.slice(0, 4).map((t) => t.id)).toEqual(["0", "1", "2", "5"]);
    expect(targets.slice(4).map((t) => t.id)).toEqual(["3", "4"]);
  });

  it("keeps best-ranked first-page slots when the kinds repeat", () => {
    const hits = Array.from({ length: 6 }, (_, i) =>
      hit("trim-in", { x: i * 10 }),
    );
    const targets = chooserTargetsOf(hits);
    expect(targets.map((t) => t.id)).toEqual(["0", "1", "2", "3", "4", "5"]);
  });

  it("keeps a seam's five edge hits as five kinds", () => {
    const targets = chooserTargetsOf([
      hit("trim-out", { x: 10 }),
      hit("fade-out", { x: 20 }),
      hit("roll", { x: 30 }),
      hit("fade-in", { x: 40 }),
      hit("trim-in", { x: 50 }),
    ]);
    expect(targets.map((t) => t.id).sort()).toEqual(["0", "1", "2", "3", "4"]);
    expect(new Set(targets.map((t) => t.kind)).size).toBe(5);
  });

  it("keeps four distinct kinds over a clip edge and ranks remaining hits for overflow", () => {
    const hits = [
      hit("envelope-point", { x: 10, detail: "1.00" }),
      hit("fade-out", { x: 20 }),
      hit("roll", { x: 30 }),
      hit("envelope-point", { x: 40, detail: "0.80" }),
      hit("fade-in", { x: 50 }),
      hit("trim-out", { x: 60 }),
      hit("trim-in", { x: 70 }),
    ];
    const targets = chooserTargetsOf(hits);
    expect(targets.slice(0, 4).map((t) => t.kind)).toEqual([
      "envelope-point",
      "fade-out",
      "seam",
      "fade-in",
    ]);
    expect(targets.slice(4).map((t) => t.id)).toEqual(["3", "5", "6"]);
  });

  it("dedupes preferredHits by chooser kind rather than raw hit kind", () => {
    const hits = [
      hit("pending-start", { x: 10 }),
      hit("pending-end", { x: 20 }),
      hit("pending-flag", { x: 30 }),
      hit("bleed-attenuation", { x: 40 }),
      hit("trim-in", { x: 50 }),
      hit("trim-out", { x: 60 }),
      hit("fade-in", { x: 70 }),
      hit("fade-out", { x: 80 }),
      hit("roll", { x: 90 }),
      hit("comment", { x: 100 }),
    ];
    const targets = chooserTargetsOf(hits);
    expect(targets.slice(0, 4).map((t) => t.kind)).toEqual([
      "suggestion",
      "trim-start",
      "trim-end",
      "fade-in",
    ]);
    expect(targets.slice(0, 4).map((t) => t.id)).toEqual(["0", "4", "5", "6"]);
    expect(targets.slice(4).map((t) => t.id)).toEqual([
      "1",
      "2",
      "3",
      "7",
      "8",
      "9",
    ]);
  });
});

describe("chooserTargetsOf tags", () => {
  const tags = (...hits: ResolvedHit[]) =>
    chooserTargetsOf(hits).map((t) => t.tag);

  it("tags two kept points with their gain", () => {
    expect(
      tags(
        hit("envelope-point", { x: 10, time: 9.8, detail: "1.00" }),
        hit("envelope-point", { x: 20, time: 10, detail: "0.80" }),
      ),
    ).toEqual(["1.00\u00d7", "0.80\u00d7"]);
  });

  it("falls back to the time when the gains repeat", () => {
    expect(
      tags(
        hit("envelope-point", { x: 10, time: 5, detail: "0.50" }),
        hit("envelope-point", { x: 20, time: 7, detail: "0.50" }),
      ),
    ).toEqual(["0:05", "0:07"]);
  });

  it("falls back to tenths, then milliseconds, when the seconds repeat", () => {
    expect(
      tags(
        hit("envelope-point", { x: 10, time: 5.1, detail: "0.50" }),
        hit("envelope-point", { x: 20, time: 5.2, detail: "0.50" }),
      ),
    ).toEqual(["0:05.1", "0:05.2"]);
    expect(
      tags(
        hit("envelope-point", { x: 10, time: 5.12, detail: "0.50" }),
        hit("envelope-point", { x: 20, time: 5.18, detail: "0.50" }),
      ),
    ).toEqual(["0:05.120", "0:05.180"]);
  });

  it("uses times for every point when one has no gain", () => {
    expect(
      tags(
        hit("envelope-point", { x: 10, time: 5, detail: "0.50" }),
        hit("envelope-point", { x: 20, time: 7 }),
      ),
    ).toEqual(["0:05", "0:07"]);
  });

  it("says nothing when even the caption's time repeats", () => {
    expect(
      tags(
        hit("envelope-point", { x: 10, time: 5.1, detail: "0.50" }),
        hit("envelope-point", { x: 20, time: 5.1, detail: "0.50" }),
      ),
    ).toEqual([undefined, undefined]);
  });

  it("draws no tag for one point", () => {
    expect(
      tags(
        hit("envelope-point", { x: 10, detail: "0.50" }),
        hit("roll", { x: 20 }),
      ),
    ).toEqual([undefined, undefined]);
  });

  it("does not tag lone points on different pages", () => {
    const targets = chooserTargetsOf([
      hit("envelope-point", { x: 10, detail: "1.00" }),
      hit("envelope-point", { x: 15, detail: "0.90" }),
      hit("roll", { x: 20 }),
      hit("comment", { x: 30 }),
      hit("chapter", { x: 40 }),
      hit("social-clip", { x: 50 }),
      hit("trim-in", { x: 60 }),
    ]);
    expect(targets.every((t) => t.tag === undefined)).toBe(true);
  });

  it("tags points on an overflow page", () => {
    const targets = chooserTargetsOf([
      hit("envelope-point", { x: 10, detail: "1.00" }),
      hit("roll", { x: 20 }),
      hit("comment", { x: 30 }),
      hit("chapter", { x: 40 }),
      hit("envelope-point", { x: 45, detail: "0.90" }),
      hit("envelope-point", { x: 50, detail: "0.80" }),
      hit("envelope-point", { x: 55, detail: "0.70" }),
    ]);
    expect(targets.slice(4).map((t) => t.tag)).toEqual([
      "0.90×",
      "0.80×",
      "0.70×",
    ]);
  });

  it("provides exact visible compact tags and preserves precise original labels", () => {
    const targets = chooserTargetsOf([
      hit("envelope-point", { time: 5.12, detail: "0.80" }),
      hit("envelope-point", { time: 5.28, detail: "0.80" }),
    ]);
    expect(targets.map((t) => t.label)).toEqual([
      "0.80× at 00:05.120",
      "0.80× at 00:05.280",
    ]);
    expect(targets.map((t) => t.accessibleLabel)).toEqual([
      "0.80× at 0:05.1",
      "0.80× at 0:05.2",
    ]);
    expect(targets.every((t) => t.accessibleLabel?.includes(t.tag!))).toBe(
      true,
    );
  });

  it("tags only the points among other kinds", () => {
    const targets = chooserTargetsOf([
      hit("envelope-point", { x: 10, detail: "1.00" }),
      hit("comment", { x: 20, detail: "Ada" }),
      hit("envelope-point", { x: 30, detail: "0.80" }),
    ]);
    expect(targets.map((t) => t.tag)).toEqual([
      "1.00\u00d7",
      undefined,
      "0.80\u00d7",
    ]);
  });
});
