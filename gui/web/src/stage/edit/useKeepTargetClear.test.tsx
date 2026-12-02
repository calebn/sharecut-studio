import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Selection } from "../../types/project";
import {
  bandLocator,
  scriptLocator,
  scriptRevealKey,
  useKeepTargetClear,
} from "./useKeepTargetClear";

function place(el: Element, top: number, bottom: number) {
  el.getBoundingClientRect = () =>
    ({ top, bottom, left: 0, right: 360, height: bottom - top }) as DOMRect;
}

/** An upright phone: the sheet rests at 748 - 360 = 388, under the band at 500. */
function mountPage() {
  document.body.innerHTML = `
    <div class="timeline-scroll"><div class="marker-lane" style="position: sticky"></div>
      <div data-hit-kind="bleed-attenuation" data-hit-id="late_gate:0"></div></div>
    <div class="bottom-sheet-root"><div class="sys-inspector--phone"></div></div>`;
  const scroller = document.querySelector<HTMLElement>(".timeline-scroll")!;
  place(scroller, 52, 700);
  place(document.querySelector(".marker-lane")!, 52, 96);
  place(document.querySelector("[data-hit-kind]")!, 500, 530);
  place(document.querySelector(".bottom-sheet-root")!, 0, 748);
  Object.defineProperty(
    document.querySelector(".sys-inspector--phone"),
    "offsetHeight",
    { value: 360 },
  );
  return scroller;
}

afterEach(() => {
  document.body.replaceChildren();
});

describe("bandLocator", () => {
  it("names the picked band, or its clip before one is picked, and nothing for other kinds", () => {
    expect(
      bandLocator({
        kind: "bleedAttenuation",
        id: "c2",
        trackId: "host",
        regionKey: "late_gate:0",
      }),
    ).toBe('[data-hit-kind="bleed-attenuation"][data-hit-id="late_gate:0"]');
    expect(
      bandLocator({
        kind: "bleedAttenuation",
        id: "c2",
        trackId: "host",
        regionKey: null,
      }),
    ).toBe('[data-clip-id="c2"]');
    expect(bandLocator({ kind: "clip", id: "c2", trackId: "host" })).toBeNull();
    expect(bandLocator(null)).toBeNull();
  });
});

describe("scriptLocator and scriptRevealKey", () => {
  const words = {
    kind: "transcriptRange",
    trackId: "host",
    startWordIndex: 3,
    endWordIndex: 4,
  } as const;
  const range = {
    kind: "range",
    target: { trackId: "host", start: 1, end: 2 },
  } as unknown as Selection;

  it("name the selected words for a word range and a time range, and nothing for a clip", () => {
    const clip = { kind: "clip", id: "c2", trackId: "host" } as const;
    expect(scriptLocator(words)).toBe(".sys-script-body [data-selected]");
    expect(scriptLocator(range)).toBe(".sys-script-body [data-selected]");
    expect(scriptLocator(clip)).toBeNull();
    expect(scriptRevealKey(words)).toBe(JSON.stringify(words));
    expect(scriptRevealKey(clip)).toBeNull();
    expect(scriptRevealKey(null)).toBeNull();
  });
});

describe("useKeepTargetClear", () => {
  it("scrolls a band above the phone Inspector sheet, which has no slot around it", () => {
    document.body.innerHTML = `
      <div class="timeline-scroll"><div class="marker-lane" style="position: sticky"></div>
        <div data-hit-kind="bleed-attenuation" data-hit-id="late_gate:0"></div></div>
      <section class="sys-inspector sys-inspector--phone"></section>`;
    const scroller = document.querySelector<HTMLElement>(".timeline-scroll")!;
    place(scroller, 52, 700);
    place(document.querySelector(".marker-lane")!, 52, 96);
    place(document.querySelector("[data-hit-kind]")!, 500, 530);
    place(document.querySelector(".sys-inspector")!, 388, 748);
    renderHook(() =>
      useKeepTargetClear(
        '[data-hit-kind="bleed-attenuation"][data-hit-id="late_gate:0"]',
      ),
    );
    expect(scroller.scrollTop).toBe(150);
    expect(scroller.style.getPropertyValue("--sheet-clearance")).toBe("312px");
  });

  it("scrolls a band the sheet covers above it and pads the scroller as deep as the sheet", () => {
    const scroller = mountPage();
    renderHook(() =>
      useKeepTargetClear(
        '[data-hit-kind="bleed-attenuation"][data-hit-id="late_gate:0"]',
      ),
    );
    // Sheet top 388; the band must end 8 px above it: 530 - 380 = 150.
    expect(scroller.scrollTop).toBe(150);
    expect(scroller.style.getPropertyValue("--sheet-clearance")).toBe("312px");
  });

  it("leaves the page alone with no band selected, and drops the padding when it ends", () => {
    const scroller = mountPage();
    const idle = renderHook(() => useKeepTargetClear(null));
    expect(scroller.scrollTop).toBe(0);
    idle.unmount();
    const active = renderHook(() =>
      useKeepTargetClear(
        '[data-hit-kind="bleed-attenuation"][data-hit-id="late_gate:0"]',
      ),
    );
    active.unmount();
    expect(scroller.style.getPropertyValue("--sheet-clearance")).toBe("");
  });

  describe("for the Script", () => {
    const WORDS = ".sys-script-body [data-selected]";
    function mountScript() {
      document.body.innerHTML = `
        <div class="sys-script-body"><button data-selected></button></div>
        <div class="bottom-sheet-root"><div class="sys-inspector--phone"></div></div>`;
      const body = document.querySelector<HTMLElement>(".sys-script-body")!;
      place(body, 100, 700);
      place(document.querySelector("[data-selected]")!, 487, 515);
      place(document.querySelector(".bottom-sheet-root")!, 0, 748);
      Object.defineProperty(
        document.querySelector(".sys-inspector--phone"),
        "offsetHeight",
        { value: 360 },
      );
      return body;
    }

    it("reveals again when the key changes", () => {
      const body = mountScript();
      const { rerender } = renderHook(
        ({ key }) => useKeepTargetClear(WORDS, false, key),
        { initialProps: { key: "a" } },
      );
      expect(body.scrollTop).toBe(135);
      body.scrollTop = 0;
      rerender({ key: "a" });
      expect(body.scrollTop).toBe(0);
      rerender({ key: "b" });
      expect(body.scrollTop).toBe(135);
    });

    it("does not reveal again when the body scrolls", () => {
      const body = mountScript();
      renderHook(() => useKeepTargetClear(WORDS, false, "a"));
      body.scrollTop = 0;
      body.dispatchEvent(new Event("scroll"));
      expect(body.scrollTop).toBe(0);
    });
  });
});
