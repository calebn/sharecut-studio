import { afterEach, describe, expect, it } from "vitest";
import { at } from "../../test/at";
import { clearClearance, keepTargetClear } from "./keepTargetClear";

function place(el: Element, top: number, bottom: number) {
  el.getBoundingClientRect = () =>
    ({ top, bottom, left: 0, right: 360, height: bottom - top }) as DOMRect;
}

afterEach(() => {
  document.body.replaceChildren();
});

describe("keepTargetClear", () => {
  it("pads the scroller as deep as the sheet covers it and scrolls the target above it", () => {
    document.body.innerHTML = `
      <div class="timeline-scroll"><div class="marker-lane"></div>
        <button data-clip-id="c2"></button></div>
      <div class="bottom-sheet-root"><div class="sys-inspector--phone"></div></div>`;
    const scroller = document.querySelector<HTMLElement>(".timeline-scroll")!;
    place(scroller, 52, 700);
    place(document.querySelector(".marker-lane")!, 52, 96);
    place(document.querySelector("[data-clip-id]")!, 600, 650);
    place(document.querySelector(".bottom-sheet-root")!, 0, 748);
    Object.defineProperty(
      document.querySelector(".sys-inspector--phone"),
      "offsetHeight",
      { value: 120 },
    );
    keepTargetClear('[data-clip-id="c2"]');
    // Sheet rests at 748 - 120 = 628; the target must end 8 px above it.
    expect(scroller.style.getPropertyValue("--sheet-clearance")).toBe("72px");
    expect(scroller.scrollTop).toBe(30);
  });

  it("never scrolls a target up under the ruler and marker lane", () => {
    document.body.innerHTML = `
      <div class="timeline-scroll"><div class="marker-lane" style="position: sticky"></div>
        <button data-clip-id="c2"></button></div>
      <div class="bottom-sheet-root"><div class="sys-inspector--phone"></div></div>`;
    const scroller = document.querySelector<HTMLElement>(".timeline-scroll")!;
    place(scroller, 52, 700);
    place(document.querySelector(".marker-lane")!, 52, 96);
    place(document.querySelector("[data-clip-id]")!, 110, 650);
    place(document.querySelector(".bottom-sheet-root")!, 0, 748);
    Object.defineProperty(
      document.querySelector(".sys-inspector--phone"),
      "offsetHeight",
      { value: 400 },
    );
    keepTargetClear('[data-clip-id="c2"]');
    expect(scroller.scrollTop).toBe(14);
  });

  it("lets a target rise to the ruler once the marker rows stop pinning", () => {
    document.body.innerHTML = `
      <div class="timeline-scroll"><div class="timeline-ruler"></div>
        <div class="marker-lane" style="position: relative"></div>
        <button data-clip-id="c2"></button></div>
      <div class="bottom-sheet-root"><div class="sys-inspector--phone"></div></div>`;
    const scroller = document.querySelector<HTMLElement>(".timeline-scroll")!;
    place(scroller, 52, 700);
    place(document.querySelector(".timeline-ruler")!, 52, 76);
    place(document.querySelector(".marker-lane")!, 76, 148);
    place(document.querySelector("[data-clip-id]")!, 110, 650);
    place(document.querySelector(".bottom-sheet-root")!, 0, 748);
    Object.defineProperty(
      document.querySelector(".sys-inspector--phone"),
      "offsetHeight",
      { value: 400 },
    );
    keepTargetClear('[data-clip-id="c2"]');
    expect(scroller.scrollTop).toBe(34);
  });

  describe("the Script", () => {
    function mountScript(words: [number, number][], sheetTop: number) {
      document.body.innerHTML = `
        <div class="sys-script-body">${words.map(() => "<button data-selected></button>").join("")}</div>
        <div class="bottom-sheet-root"><div class="sys-inspector--phone"></div></div>`;
      const body = document.querySelector<HTMLElement>(".sys-script-body")!;
      place(body, 100, 700);
      document
        .querySelectorAll("[data-selected]")
        .forEach((word, i) => place(word, ...at(words, i)));
      place(document.querySelector(".bottom-sheet-root")!, 0, 748);
      Object.defineProperty(
        document.querySelector(".sys-inspector--phone"),
        "offsetHeight",
        { value: 748 - sheetTop },
      );
      return body;
    }

    it("scrolls a word under the sheet above it and pads the body as deep as the sheet", () => {
      const body = mountScript([[487, 515]], 388);
      keepTargetClear(".sys-script-body [data-selected]");
      expect(body.scrollTop).toBe(155);
      expect(body.style.getPropertyValue("--sheet-clearance")).toBe("312px");
    });

    it("keeps the grips under the last word clear of the sheet", () => {
      const body = mountScript([[212, 240]], 248);
      keepTargetClear(".sys-script-body [data-selected]");
      expect(body.scrollTop).toBe(20);
    });

    it("leaves a word that is already clear of the sheet where it is", () => {
      const body = mountScript([[272, 300]], 388);
      keepTargetClear(".sys-script-body [data-selected]");
      expect(body.scrollTop).toBe(0);
    });

    it("keeps a range clear as one block and stops its top at the body top", () => {
      const body = mountScript(
        [
          [420, 448],
          [600, 628],
        ],
        388,
      );
      keepTargetClear(".sys-script-body [data-selected]");
      expect(body.scrollTop).toBe(268);
      const tall = mountScript(
        [
          [150, 178],
          [680, 708],
        ],
        388,
      );
      keepTargetClear(".sys-script-body [data-selected]");
      expect(tall.scrollTop).toBe(50);
    });

    it("sets the padding but does not scroll when the sheet reaches the top of the body", () => {
      const body = mountScript([[487, 515]], 108);
      keepTargetClear(".sys-script-body [data-selected]");
      expect(body.scrollTop).toBe(0);
      expect(body.style.getPropertyValue("--sheet-clearance")).toBe("592px");
    });

    it("replaces an earlier smaller clearance with the larger one", () => {
      const body = mountScript([[487, 515]], 388);
      body.style.setProperty("--sheet-clearance", "100px");
      keepTargetClear(".sys-script-body [data-selected]");
      expect(body.style.getPropertyValue("--sheet-clearance")).toBe("312px");
      const covered = mountScript([[487, 515]], 108);
      covered.style.setProperty("--sheet-clearance", "312px");
      keepTargetClear(".sys-script-body [data-selected]");
      expect(covered.style.getPropertyValue("--sheet-clearance")).toBe("592px");
    });

    it("drops the padding of a Script body when asked to clear", () => {
      const body = mountScript([[487, 515]], 388);
      keepTargetClear(".sys-script-body [data-selected]");
      clearClearance();
      expect(body.style.getPropertyValue("--sheet-clearance")).toBe("");
    });
  });
});
