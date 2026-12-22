import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { ScriptHost } from "./ScriptHost";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.removeAttribute("data-frame-short");
});

/** Past any size report a new observer still owes: two frames and a task. */
const settled = () =>
  new Promise<void>((resolve) =>
    requestAnimationFrame(() =>
      requestAnimationFrame(() => setTimeout(resolve)),
    ),
  );

const top = (selector: string) =>
  host?.querySelector(selector)?.getBoundingClientRect().top;

describe("ScriptHost selection grips in a short frame", () => {
  it("stay on their words when Find opens above them", async () => {
    document.documentElement.setAttribute("data-frame-short", "");
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("one", 0, 1),
          scriptWord("two", 1, 2),
          scriptWord("three", 2, 5),
        ]),
      ],
    });
    host = document.createElement("div");
    host.style.cssText =
      "inline-size:700px;block-size:300px;display:flex;flex-direction:column";
    document.body.appendChild(host);
    root = createRoot(host);
    root.render(createElement(ScriptHost, { layout: "phone" }));
    await vi.waitFor(() => expect(top('[data-stop="0"]')).toBeDefined());
    useDawStore.getState().setSelection(
      {
        kind: "transcriptRange",
        trackId: "host",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 1,
      },
      { shownOn: ["script"] },
    );
    const onWord = () =>
      expect(top('.sys-handle[data-edge="start"]')).toBeCloseTo(
        top('[data-stop="0"]') ?? Number.NaN,
        0,
      );
    await vi.waitFor(onWord);
    await document.fonts.ready;
    // Or that late report would move the grips after Find has opened.
    await settled();
    const before = top('[data-stop="0"]') ?? Number.NaN;
    useDawStore.getState().setTranscriptFindReplaceOpen(true);
    await vi.waitFor(() =>
      expect(top('[data-stop="0"]')).toBeGreaterThan(before + 1),
    );
    await vi.waitFor(onWord);
  });
});
