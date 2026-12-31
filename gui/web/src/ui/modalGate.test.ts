import { afterEach, describe, expect, it } from "vitest";
import {
  acquireInert,
  closeOverlay,
  isInnermostOverlay,
  openOverlay,
  overlayOpen,
  releaseInert,
  subscribeModalOpen,
} from "./modalGate";

describe("modalGate stack rank", () => {
  const layers: ReturnType<typeof openOverlay>[] = [];
  afterEach(() => {
    for (const layer of layers.splice(0)) closeOverlay(layer);
  });

  it("keeps a later popover innermost when a keyed sheet remounts", () => {
    const sheet = openOverlay(false, [], () => undefined, "inspector");
    layers.push(sheet);
    const popover = openOverlay(false);
    layers.push(popover);
    expect(isInnermostOverlay(popover)).toBe(true);

    closeOverlay(sheet);
    const remounted = openOverlay(false, [], () => undefined, "inspector");
    layers.push(remounted);

    expect(isInnermostOverlay(popover)).toBe(true);
    expect(isInnermostOverlay(remounted)).toBe(false);
    expect(overlayOpen()).toBe(true);
  });

  it("puts a sheet that was closed and is opened again over the ones opened meanwhile", async () => {
    const before = openOverlay(false, [], () => undefined, "studio");
    closeOverlay(before);
    await Promise.resolve();
    const comments = openOverlay(false, [], () => undefined, "comments");
    layers.push(comments);
    const again = openOverlay(false, [], () => undefined, "studio");
    layers.push(again);
    expect(isInnermostOverlay(again)).toBe(true);
  });

  it("keeps a modal innermost over a remounted sheet", () => {
    const sheet = openOverlay(false, [], () => undefined, "inspector");
    layers.push(sheet);
    const modal = openOverlay(true);
    layers.push(modal);
    closeOverlay(sheet);
    const remounted = openOverlay(false, [], () => undefined, "inspector");
    layers.push(remounted);
    expect(isInnermostOverlay(modal)).toBe(true);
    expect(isInnermostOverlay(remounted)).toBe(false);
  });

  it("marks covered sibling modal panels inert and un-inerts them before closing listeners run", () => {
    const panelA = document.createElement("div");
    const panelB = document.createElement("div");
    document.body.append(panelA, panelB);
    let panelAInertDuringCloseNotify: boolean | undefined;
    let unsubscribe: () => void = () => undefined;
    try {
      const layerA = openOverlay(true, [], () => undefined, undefined, panelA);
      layers.push(layerA);
      expect(panelA.inert).not.toBe(true);

      const layerB = openOverlay(true, [], () => undefined, undefined, panelB);
      layers.push(layerB);
      expect(panelA.inert).toBe(true);
      expect(panelB.inert).not.toBe(true);

      unsubscribe = subscribeModalOpen(() => {
        panelAInertDuringCloseNotify = panelA.inert;
      });
      closeOverlay(layerB);
      layers.pop();
      expect(panelAInertDuringCloseNotify).toBe(false);
      expect(panelA.inert).toBe(false);
      expect(panelB.inert).not.toBe(true);
    } finally {
      unsubscribe();
      panelA.remove();
      panelB.remove();
    }
  });

  it("marks an outer modal panel inert when a covering modal has no panel", () => {
    const panelA = document.createElement("div");
    document.body.append(panelA);
    try {
      const layerA = openOverlay(true, [], () => undefined, undefined, panelA);
      layers.push(layerA);
      const layerB = openOverlay(true);
      layers.push(layerB);
      expect(panelA.inert).toBe(true);

      closeOverlay(layerB);
      layers.pop();
      expect(panelA.inert).toBe(false);
    } finally {
      panelA.remove();
    }
  });

  it("clears covered inert on an outer modal closed out of order", () => {
    const panelA = document.createElement("div");
    const panelB = document.createElement("div");
    document.body.append(panelA, panelB);
    try {
      const layerA = openOverlay(true, [], () => undefined, undefined, panelA);
      layers.push(layerA);
      const layerB = openOverlay(true, [], () => undefined, undefined, panelB);
      layers.push(layerB);
      expect(panelA.inert).toBe(true);

      closeOverlay(layerA);
      expect(panelA.inert).toBe(false);
      expect(panelB.inert).not.toBe(true);
    } finally {
      panelA.remove();
      panelB.remove();
    }
  });

  it("does not set an outer modal panel inert when it contains the inner modal panel", () => {
    const panelA = document.createElement("div");
    const panelB = document.createElement("div");
    panelA.append(panelB);
    document.body.append(panelA);
    try {
      const layerA = openOverlay(true, [], () => undefined, undefined, panelA);
      layers.push(layerA);
      const layerB = openOverlay(true, [], () => undefined, undefined, panelB);
      layers.push(layerB);
      expect(panelA.inert).not.toBe(true);
      expect(panelB.inert).not.toBe(true);
    } finally {
      panelA.remove();
    }
  });
});

describe("modalGate ref-counted inert", () => {
  it("keeps an element inert until the last owner releases and restores initial state", () => {
    const el = document.createElement("div");
    const first = Symbol("first");
    const second = Symbol("second");
    const unknown = Symbol("unknown");

    acquireInert(el, first);
    expect(el.inert).toBe(true);

    acquireInert(el, first);
    acquireInert(el, second);
    expect(el.inert).toBe(true);

    releaseInert(el, unknown);
    expect(el.inert).toBe(true);

    releaseInert(el, second);
    expect(el.inert).toBe(true);

    releaseInert(el, second);
    expect(el.inert).toBe(true);

    releaseInert(el, first);
    expect(el.inert).toBe(false);
  });

  it("preserves a pre-existing inert=true state when all owners release", () => {
    const el = document.createElement("div");
    el.inert = true;
    const owner = Symbol("owner");

    acquireInert(el, owner);
    expect(el.inert).toBe(true);

    releaseInert(el, owner);
    expect(el.inert).toBe(true);
  });
});
