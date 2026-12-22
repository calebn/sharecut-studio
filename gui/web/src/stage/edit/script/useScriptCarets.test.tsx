import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import { sessionRoster } from "../../../test/fixtures";
import type { ScriptModel } from "./scriptModel";
import { useScriptCarets } from "./useScriptCarets";

const ANCHOR = "transcript:word:abc";
const MODEL = {
  turns: [{ words: [{ anchor: ANCHOR, index: 4 }] }],
} as unknown as ScriptModel;

const guest = (client_id: string, seat: number) => ({
  client_id,
  role: "viewer",
  seat: { base: "Guest", n: seat },
  last_seen_ns: Date.now() * 1e6,
  meta: {
    display_name: "Guest",
    cursor: { anchor: ANCHOR, x: 0, y: 0 },
  },
});

describe("useScriptCarets", () => {
  beforeEach(() => {
    useDawStore.setState({ localClientId: "me" });
  });

  it("names two people both called Guest with their numbers", () => {
    act(() =>
      useDawStore.setState({
        sessionClients: sessionRoster([
          { client_id: "me", role: "viewer" },
          guest("g1", 1),
          guest("g2", 2),
        ]),
      }),
    );
    const { result } = renderHook(() => useScriptCarets(MODEL, []));
    expect(result.current.map((caret) => caret.person?.name)).toEqual([
      "Guest",
      "Guest ·2",
    ]);
  });

  it("draws a guest who joins later and follows a new model", () => {
    const own: never[] = [];
    const me = { client_id: "me", role: "viewer" };
    act(() => useDawStore.setState({ sessionClients: sessionRoster([me]) }));
    const { result, rerender } = renderHook(
      (model: ScriptModel) => useScriptCarets(model, own),
      { initialProps: MODEL },
    );
    expect(result.current).toEqual([]);

    act(() =>
      useDawStore.setState({
        sessionClients: sessionRoster([me, guest("g1", 1)]),
      }),
    );
    expect(result.current.map((caret) => caret.before)).toEqual([4]);

    rerender({
      turns: [{ words: [{ anchor: ANCHOR, index: 9 }] }],
    } as unknown as ScriptModel);
    expect(result.current.map((caret) => caret.before)).toEqual([9]);
  });
});
