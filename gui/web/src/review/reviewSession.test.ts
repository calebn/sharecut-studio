import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { planDecision } from "./advance";
import type { ReviewEntry } from "./reviewItems";
import type { ReviewItem } from "./reviewQueueModel";
import {
  mergeOpen,
  type ReviewSession,
  reviewSession,
  type SessionAction,
  useReviewSession,
} from "./reviewSession";

const entry = (id: string, at: number, over: Partial<ReviewItem> = {}) =>
  ({
    item: { id, kind: "filler", at, savedSeconds: 0.5, ...over },
    content: { row: { snippet: id, time: "" }, card: { title: id, time: "" } },
  }) satisfies ReviewEntry;

const A = entry("a", 1);
const B = entry("b", 2);
const C = entry("c", 3);
const OPEN = [A, B, C];

const start = (selectedId: string | null = "a"): ReviewSession => ({
  decided: new Map(),
  selectedId,
  filter: "all",
  speaker: null,
  sort: "kind",
  looksRight: new Set(),
  words: new Map(),
  chosen: true,
});

const decide = (s: ReviewSession, ids: string[], open = OPEN) => {
  const merged = mergeOpen(open, s.decided);
  const plan = planDecision(
    merged.map((e) => e.item),
    ids,
    "applied",
  );
  return reviewSession(s, { type: "decided", plan, snapshot: merged });
};

const ids = (list: readonly ReviewEntry[]) => list.map((e) => e.item.id);
const resultOf = (list: readonly ReviewEntry[], id: string) =>
  list.find((e) => e.item.id === id)?.item.result;

describe("decided", () => {
  it("records the ids, their order and the next selection", () => {
    const s = decide(start(), ["a", "b"]);
    expect([...s.decided.keys()]).toEqual(["a", "b"]);
    expect(s.selectedId).toBe("c");
    expect(resultOf(mergeOpen(OPEN, s.decided), "a")).toBe("applied");
  });

  it("is a no-op on an id that is already decided", () => {
    const once = decide(start(), ["a"]);
    expect(decide(once, ["a"])).toBe(once);
  });

  it("ignores an open item that already carries a result", () => {
    const done = entry("d", 0, { result: "kept" });
    const s = decide(start(null), ["d"], [done, ...OPEN]);
    expect(s.decided.size).toBe(0);
  });

  it("freezes the pre-decision item and content", () => {
    const s = decide(start(), ["a"]);
    expect(s.decided.get("a")?.entry.item.at).toBe(1);
    expect(s.decided.get("a")?.entry.content.card.title).toBe("a");
  });
});

describe("words that move because one before them became several", () => {
  const word = (index: number, text: string) => ({
    ...entry(`word:host::${index}`, index, { kind: "unsure-word" }),
    content: {
      row: { snippet: text, time: "" },
      card: {
        title: text,
        time: "",
        unsure: { word: text, guess: text, id: text, editorIdentity: text },
      },
    },
  });
  const observed = (s: ReviewSession, ...open: ReviewEntry[]) =>
    reviewSession(s, { type: "observed", open });
  const before = [word(3, "alot"), word(7, "cat"), word(8, "dog")];
  const after = [word(8, "cat"), word(9, "dog")];
  const fixed = () => {
    const s = observed(start("word:host::3"), ...before);
    return observed(decide(s, ["word:host::3"], before), ...after);
  };

  it("keeps the word that was selected", () => {
    const s = fixed();
    expect(s.selectedId).toBe("word:host::8");
    expect(observed(s, ...after)).toBe(s);
    const back = observed(s, ...before);
    expect(back.selectedId).toBe("word:host::3");
    expect(back.decided.size).toBe(0);
  });

  it("tells two words apart that look the same", () => {
    const twins = [word(3, "no"), word(4, "no"), word(5, "cat")];
    const s = observed(start("word:host::3"), ...twins);
    expect(s.selectedId).toBe("word:host::3");
    const next = observed(decide(s, ["word:host::3"], twins), ...twins);
    expect(next.selectedId).toBe("word:host::4");
    expect([...next.decided.keys()]).toEqual(["word:host::3"]);
  });

  it("shows a word that comes to the place of one just decided", () => {
    let s = observed(start("word:host::8"), ...before);
    s = decide(s, ["word:host::8"], before);
    const now = [word(8, "cat")];
    s = observed(observed(s, ...now), ...now);
    const merged = mergeOpen(now, s.decided);
    expect(resultOf(merged, "word:host::8")).toBeUndefined();
    expect(resultOf(merged, "word:host::8~")).toBe("applied");
  });

  it("stays on a decided word whose place another takes", () => {
    let s = observed(start("word:host::3"), ...before);
    s = observed(decide(s, ["word:host::3"], before), ...before.slice(1));
    s = reviewSession(s, { type: "select", id: "word:host::3" });
    s = observed(s, word(3, "cat"), word(4, "dog"));
    expect(s.selectedId).toBe("word:host::3~");
    expect(s.decided.get("word:host::3~")?.entry.content.card.title).toBe(
      "alot",
    );
  });

  it("does not take a word for the decided one whose place it has", () => {
    let s = decide(fixed(), ["word:host::8"], after);
    s = observed(s, word(9, "dog"));
    // The next fix, before both, moves "dog" on to where nothing was, and "bird" to 8.
    const now = [word(8, "bird"), word(10, "dog")];
    s = observed(s, ...now);
    expect(s.selectedId).toBe("word:host::10");
    const merged = mergeOpen(now, s.decided);
    expect(merged.map((e) => e.content.card.title)).toEqual([
      "bird",
      "dog",
      "alot",
      "cat",
    ]);
    expect(resultOf(merged, "word:host::8")).toBeUndefined();
    expect(new Set(ids(merged)).size).toBe(4);
  });
});

describe("observed", () => {
  it("keeps a Decided row after its id leaves the open list", () => {
    let s = decide(start(), ["a"]);
    s = reviewSession(s, { type: "observed", open: [B, C] });
    expect(s.decided.get("a")?.left).toBe(true);
    const merged = mergeOpen([B, C], s.decided);
    expect(ids(merged)).toEqual(["b", "c", "a"]);
    expect(resultOf(merged, "a")).toBe("applied");
  });

  it("keeps the entry decided while a snapshot still lists the id", () => {
    let s = decide(start(), ["a"]);
    s = reviewSession(s, { type: "observed", open: OPEN });
    expect(s.decided.get("a")?.left).toBe(false);
    expect(resultOf(mergeOpen(OPEN, s.decided), "a")).toBe("applied");
  });

  it("drops an entry that left and is open again, and selects it", () => {
    let s = decide(start(), ["a"]);
    s = reviewSession(s, { type: "observed", open: [B, C] });
    s = reviewSession(s, { type: "select", id: "c" });
    s = reviewSession(s, { type: "observed", open: OPEN });
    expect(s.decided.size).toBe(0);
    expect(s.selectedId).toBe("a");
    expect(resultOf(mergeOpen(OPEN, s.decided), "a")).toBeUndefined();
  });

  it("renders a restored id as open before the observed dispatch", () => {
    let s = decide(start(), ["a"]);
    s = reviewSession(s, { type: "observed", open: [B, C] });
    expect(resultOf(mergeOpen(OPEN, s.decided), "a")).toBeUndefined();
  });

  it("selects the lowest decide order among restored ids and clears their marks", () => {
    let s = decide(start(), ["b", "a"]);
    s = reviewSession(s, { type: "looksRight", id: "a" });
    s = reviewSession(s, { type: "looksRight", id: "c" });
    s = reviewSession(s, { type: "observed", open: [C] });
    s = reviewSession(s, { type: "observed", open: OPEN });
    expect(s.selectedId).toBe("b");
    expect([...s.looksRight]).toEqual(["c"]);
  });

  it("is idempotent for the same snapshot", () => {
    const s = decide(start(), ["a"]);
    const once = reviewSession(s, { type: "observed", open: [B, C] });
    expect(reviewSession(once, { type: "observed", open: [B, C] })).toBe(once);
    const again = reviewSession(start(), { type: "observed", open: OPEN });
    expect(again.selectedId).toBe("a");
    expect(reviewSession(again, { type: "observed", open: OPEN })).toBe(again);
  });

  it("moves selection on when the selected id vanishes", () => {
    const s = reviewSession(start("a"), {
      type: "observed",
      open: [B, C],
    });
    expect(s.selectedId).toBe("b");
  });

  it("selects the first undecided item when nothing was selected", () => {
    const s = reviewSession(start(null), { type: "observed", open: OPEN });
    expect(s.selectedId).toBe("a");
  });
});

describe("revert", () => {
  it("drops the entry and its Looks-right mark, then selects it", () => {
    let s = decide(start(), ["a", "b"]);
    s = reviewSession(s, { type: "looksRight", id: "a" });
    s = reviewSession(s, { type: "revert", ids: ["a", "b"] });
    expect(s.decided.size).toBe(0);
    expect(s.looksRight.size).toBe(0);
    expect(s.selectedId).toBe("a");
  });

  it("clears Looks right on the held ids when no row was decided", () => {
    let s = start();
    s = reviewSession(s, { type: "looksRight", id: "a" });
    s = reviewSession(s, { type: "looksRight", id: "b" });
    const out = reviewSession(s, {
      type: "revert",
      ids: ["zzz"],
      hold: ["a"],
    });
    expect([...out.looksRight]).toEqual(["b"]);
    expect(out.decided).toBe(s.decided);
    expect(out.selectedId).toBe(s.selectedId);
  });

  it("leaves the state alone when the held ids are not marked", () => {
    const s = start();
    expect(
      reviewSession(s, { type: "revert", ids: ["zzz"], hold: ["a"] }),
    ).toBe(s);
  });

  it("is a no-op for an id that is not decided", () => {
    const s = start();
    expect(reviewSession(s, { type: "revert", ids: ["zzz"] })).toBe(s);
  });
});

describe("revert with a speaker filter", () => {
  const host = { id: "host", label: "Host" };
  const guest = { id: "guest", label: "Guest" };
  const open = [
    entry("a", 1, { speaker: host }),
    entry("b", 2, { speaker: guest }),
    entry("c", 3, { speaker: host }),
    entry("d", 4, { speaker: guest }),
  ];
  const decidedThenChip = (ids: string[], chip: string | null) => {
    const s = decide(start(), ids, open);
    return reviewSession(s, { type: "speaker", speaker: chip });
  };

  it("does not leave the restored row hidden by the chip", () => {
    const s = decidedThenChip(["a"], "guest");
    const next = reviewSession(s, { type: "revert", ids: ["a"] });
    expect(next.selectedId).toBe("a");
    expect(next.speaker).toBeNull();
  });

  it("keeps the speaker when the restored row is inside it", () => {
    const s = decidedThenChip(["b"], "guest");
    const next = reviewSession(s, { type: "revert", ids: ["b"] });
    expect(next.selectedId).toBe("b");
    expect(next.speaker).toBe("guest");
  });

  it("leaves the speaker and the selection when the selection moved on", () => {
    const s = decidedThenChip(["a"], "guest");
    const next = reviewSession(s, { type: "revert", ids: ["a"], from: "zzz" });
    expect(next.selectedId).toBe(s.selectedId);
    expect(next.speaker).toBe("guest");
  });

  it("follows and clears the speaker when from is the selection", () => {
    const s = decidedThenChip(["a"], "guest");
    const next = reviewSession(s, {
      type: "revert",
      ids: ["a"],
      from: s.selectedId,
    });
    expect(next.selectedId).toBe("a");
    expect(next.speaker).toBeNull();
  });

  it("keeps the speaker and follows when the restored row has no speaker", () => {
    const rows = [entry("n", 1), entry("b", 2, { speaker: guest })];
    const s = reviewSession(decide(start("n"), ["n"], rows), {
      type: "speaker",
      speaker: "guest",
    });
    const next = reviewSession(s, { type: "revert", ids: ["n"] });
    expect(next.selectedId).toBe("n");
    expect(next.speaker).toBe("guest");
  });

  it("takes the owner from the first restored row of several", () => {
    const first = decidedThenChip(["a", "b"], "guest");
    const keeps = reviewSession(first, { type: "revert", ids: ["b", "a"] });
    expect(keeps.selectedId).toBe("b");
    expect(keeps.speaker).toBe("guest");
    const clears = reviewSession(first, { type: "revert", ids: ["a", "b"] });
    expect(clears.selectedId).toBe("a");
    expect(clears.speaker).toBeNull();
  });
});

describe("mergeOpen", () => {
  it("lists decided entries that are not open after the open ones, in decide order", () => {
    let s = decide(start(), ["c", "a"]);
    s = reviewSession(s, { type: "observed", open: [B] });
    expect(ids(mergeOpen([B], s.decided))).toEqual(["b", "c", "a"]);
  });
});

describe("useReviewSession", () => {
  it("decides on the merged items and reverts", () => {
    const { result } = renderHook(() => useReviewSession(OPEN));
    expect(result.current.props.selectedId).toBe("a");
    let plan: ReturnType<typeof result.current.decide> = null;
    act(() => {
      plan = result.current.decide({ ids: ["a"], result: "applied" });
    });
    expect(plan).not.toBeNull();
    expect(result.current.props.selectedId).toBe("b");
    expect(result.current.props.items.find((i) => i.id === "a")?.result).toBe(
      "applied",
    );
    act(() => {
      expect(
        result.current.decide({ ids: ["a"], result: "applied" }),
      ).toBeNull();
    });
    act(() => result.current.revert(["a"]));
    expect(result.current.props.selectedId).toBe("a");
    expect(result.current.props.items.find((i) => i.id === "a")?.result).toBe(
      undefined,
    );
  });

  it("leaves an entry that already left to observed, which reselects it on return", () => {
    const { result, rerender } = renderHook(
      ({ open }) => useReviewSession(open),
      { initialProps: { open: OPEN } },
    );
    act(() => {
      result.current.decide({ ids: ["a"], result: "applied" });
    });
    rerender({ open: [B, C] });
    act(() => result.current.props.onSelect("c"));
    act(() => result.current.revert(["a"]));
    expect(result.current.props.items.find((i) => i.id === "a")?.result).toBe(
      "applied",
    );
    expect(result.current.props.selectedId).toBe("c");
    rerender({ open: OPEN });
    expect(result.current.props.items.find((i) => i.id === "a")?.result).toBe(
      undefined,
    );
    expect(result.current.props.selectedId).toBe("a");
  });

  it("reverts, reselects and lets a reverted entry be decided again", () => {
    const { result } = renderHook(() => useReviewSession(OPEN));
    act(() => {
      result.current.decide({ ids: ["b"], result: "applied" });
    });
    act(() => result.current.revert(["b"]));
    expect(result.current.props.items.find((i) => i.id === "b")?.result).toBe(
      undefined,
    );
    expect(result.current.props.selectedId).toBe("b");
    let again: ReturnType<typeof result.current.decide> = null;
    act(() => {
      again = result.current.decide({ ids: ["b"], result: "applied" });
    });
    expect(again).not.toBeNull();
  });

  it("takes the reverted row's selection back only while the user is still where the decision moved", () => {
    const { result } = renderHook(() => useReviewSession(OPEN));
    act(() => {
      result.current.decide({ ids: ["a"], result: "applied" });
    });
    act(() => result.current.props.onSelect("c"));
    act(() => result.current.revert(["a"], "b"));
    expect(result.current.props.selectedId).toBe("c");
    act(() => {
      result.current.decide({ ids: ["b"], result: "applied" });
    });
    act(() => result.current.revert(["b"], "c"));
    expect(result.current.props.selectedId).toBe("b");
  });

  it("sends only unclaimed ids when a group repeats a claimed one", () => {
    const { result } = renderHook(() => useReviewSession(OPEN));
    const plans: (ReturnType<typeof result.current.decide> | null)[] = [];
    act(() => {
      plans.push(result.current.decide({ ids: ["a"], result: "applied" }));
      plans.push(result.current.decide({ ids: ["a", "b"], result: "applied" }));
    });
    expect(plans.map((p) => p?.decidedIds)).toEqual([["a"], ["b"]]);
    expect(result.current.props.selectedId).toBe("c");
  });

  it("gives one plan for two decides inside one act", () => {
    const { result } = renderHook(() => useReviewSession(OPEN));
    const plans: unknown[] = [];
    act(() => {
      plans.push(result.current.decide({ ids: ["a"], result: "applied" }));
      plans.push(result.current.decide({ ids: ["a"], result: "kept" }));
    });
    expect(plans.filter(Boolean)).toHaveLength(1);
  });

  it("serves the snapshot content of a decided entry", () => {
    const { result, rerender } = renderHook(
      ({ open }) => useReviewSession(open),
      { initialProps: { open: OPEN } },
    );
    act(() => {
      result.current.decide({ ids: ["a"], result: "kept" });
    });
    rerender({ open: [B, C] });
    const decided = result.current.props.items.find((i) => i.id === "a");
    expect(decided?.result).toBe("kept");
    expect(result.current.props.content(decided as ReviewItem).card.title).toBe(
      "a",
    );
  });
});

describe("speaker filter", () => {
  const host = { id: "host", label: "Host" };
  const guest = { id: "guest", label: "Guest" };
  const two = [
    entry("a", 1, { speaker: host }),
    entry("b", 2, { speaker: guest }),
  ];

  it("keeps the speaker while both people still have edits", () => {
    const s = reviewSession(start(), { type: "speaker", speaker: "guest" });
    expect(reviewSession(s, { type: "observed", open: two }).speaker).toBe(
      "guest",
    );
  });

  it("drops the speaker when that person has no edits left", () => {
    const s = reviewSession(start(), { type: "speaker", speaker: "guest" });
    const next = reviewSession(s, { type: "observed", open: [two[0]!] });
    expect(next.speaker).toBeNull();
  });

  it("decides the next item inside the chosen person's edits", () => {
    const open = [
      entry("a", 1, { speaker: host }),
      entry("b", 2, { speaker: guest }),
      entry("c", 3, { speaker: host }),
    ];
    const items = open.map((e) => e.item);
    const plan = planDecision(items, ["a"], "applied", { speaker: "host" });
    expect(plan.selectedId).toBe("c");
  });

  it("ends the filter when a restored decision belongs to someone it hides", () => {
    const back = entry("b", 2, { speaker: guest });
    const decided = new Map([["b", { entry: back, left: true }]]);
    const s = {
      ...start(),
      speaker: "host",
      decided,
    };
    const next = reviewSession(s, { type: "observed", open: two });
    expect(next.selectedId).toBe("b");
    expect(next.speaker).toBeNull();
  });

  it("ends the filter once that person has decided every edit, so the others come up", () => {
    const decidedHost = entry("a", 1, { speaker: host, result: "applied" });
    const open = [decidedHost, two[1]!];
    const s = { ...start(null), speaker: "host" };
    const next = reviewSession(s, { type: "observed", open });
    expect(next.speaker).toBeNull();
    expect(next.selectedId).toBe("b");
  });
});

describe("opening selection", () => {
  const check = entry("chk", 0, { kind: "check" });
  const word = entry("w", 0, { kind: "unsure-word" });
  const comment = entry("cm", 0, { kind: "comment" });
  const opening = (open: readonly ReviewEntry[], selectedId?: string) =>
    renderHook(({ list }) => useReviewSession(list, { selectedId }), {
      initialProps: { list: open },
    });
  const unchosen = (selectedId: string | null = "a") => ({
    ...start(selectedId),
    chosen: false,
  });
  const seen = (s: ReviewSession, open: readonly ReviewEntry[]) =>
    reviewSession(s, { type: "observed", open });

  it("moves to a Check that arrives before any choice", () => {
    const s = seen(unchosen(), [check, ...OPEN]);
    expect(s.selectedId).toBe("chk");
    expect(s.chosen).toBe(false);
  });

  it("moves to a Check that arrives after mount through the hook", () => {
    const { result, rerender } = opening(OPEN);
    expect(result.current.props.selectedId).toBe("a");
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("chk");
  });

  it("moves to late unsure words, then to a later Check", () => {
    let s = seen(unchosen(), [word, ...OPEN]);
    expect(s.selectedId).toBe("w");
    s = seen(s, [check, word, ...OPEN]);
    expect(s.selectedId).toBe("chk");
  });

  it("moves to a late comment ahead of the fillers", () => {
    expect(seen(unchosen(), [comment, ...OPEN]).selectedId).toBe("cm");
  });

  it("keeps the selected row when a Check arrives after a select", () => {
    const { result, rerender } = opening(OPEN);
    act(() => result.current.props.onSelect("b"));
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("b");
  });

  it("keeps a pickup when a Check arrives", () => {
    const { result, rerender } = opening(OPEN, "b");
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("b");
  });

  it("keeps a chosen selection when a Check arrives", () => {
    expect(seen(start("a"), [check, ...OPEN]).selectedId).toBe("a");
  });

  it("returns the same state while the first undecided item is unchanged", () => {
    const once = seen(unchosen(), [check, ...OPEN]);
    expect(seen(once, [check, ...OPEN])).toBe(once);
    const same = seen(unchosen(), OPEN);
    expect(seen(same, OPEN)).toBe(same);
  });

  it("ends the phase when a decision lands", () => {
    const { result, rerender } = opening(OPEN);
    act(() => {
      result.current.decide({ ids: ["a"], result: "applied" });
    });
    expect(result.current.props.selectedId).toBe("b");
    rerender({ list: [check, B, C] });
    expect(result.current.props.selectedId).toBe("b");
  });

  it("ends the phase on revert, so a restored row beats a late Check", () => {
    const { result, rerender } = opening(OPEN);
    act(() => {
      result.current.decide({ ids: ["a"], result: "applied" });
    });
    act(() => result.current.revert(["a"]));
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("a");
  });

  it.each<[string, SessionAction]>([
    ["select", { type: "select", id: "a" }],
    ["looksRight", { type: "looksRight", id: "a" }],
    ["filter", { type: "filter", filter: "all" }],
    ["speaker", { type: "speaker", speaker: null }],
    ["sort", { type: "sort", sort: "time" }],
    ["engage", { type: "engage" }],
  ])("ends the phase on %s", (_name, action) => {
    const s = reviewSession(unchosen(), action);
    expect(s.chosen).toBe(true);
    expect(seen(s, [check, ...OPEN]).selectedId).toBe("a");
  });

  it("ends the phase on a decision and on a revert", () => {
    const decided = reviewSession(unchosen(), {
      type: "decided",
      plan: planDecision(
        OPEN.map((e) => e.item),
        ["a"],
        "applied",
      ),
      snapshot: OPEN,
    });
    expect(decided.chosen).toBe(true);
    const rewound = { ...decided, chosen: false };
    const reverted = reviewSession(rewound, { type: "revert", ids: ["a"] });
    expect(reverted.chosen).toBe(true);
  });

  it("does not end the phase for an observed", () => {
    expect(seen(unchosen(), OPEN).chosen).toBe(false);
  });

  it("starts chosen only for a pickup", () => {
    expect(opening(OPEN, "b").result.current.props.selectedId).toBe("b");
    expect(opening(OPEN, "b").result.current.props.onEngage).toBeUndefined();
    const { result, rerender } = opening(OPEN);
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("chk");
  });

  it("selects the first item to arrive in an empty queue", () => {
    const { result, rerender } = opening([]);
    expect(result.current.props.selectedId).toBeNull();
    rerender({ list: OPEN });
    expect(result.current.props.selectedId).toBe("a");
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("chk");
  });

  it("opens a checks-only queue on the Check", () => {
    const s = seen(unchosen(null), [check]);
    expect(s.selectedId).toBe("chk");
  });

  it("applies the session filter while re-deriving", () => {
    const s = seen({ ...unchosen(), filter: "suggestions" }, [check, ...OPEN]);
    expect(s.selectedId).toBe("a");
  });

  it("engage on the hook ends the phase through onEngage", () => {
    const { result, rerender } = opening(OPEN);
    expect(result.current.props.onEngage).toBeTypeOf("function");
    act(() => result.current.props.onEngage?.());
    expect(result.current.props.onEngage).toBeUndefined();
    rerender({ list: [check, ...OPEN] });
    expect(result.current.props.selectedId).toBe("a");
  });
});
