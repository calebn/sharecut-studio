import { describe, expect, it, vi } from "vitest";
import { deliverChapterAdd, mountDeliverChapterAdd } from "./deliverChapterAdd";

describe("deliverChapterAdd", () => {
  it("holds the mounted Add until it unmounts", () => {
    const add = vi.fn();
    const unmount = mountDeliverChapterAdd(add);
    expect(deliverChapterAdd()).toBe(add);
    unmount();
    expect(deliverChapterAdd()).toBeNull();
  });

  it("keeps a newer Add when an older one unmounts late", () => {
    const older = vi.fn();
    const newer = vi.fn();
    const unmountOlder = mountDeliverChapterAdd(older);
    const unmountNewer = mountDeliverChapterAdd(newer);
    unmountOlder();
    expect(deliverChapterAdd()).toBe(newer);
    unmountNewer();
    expect(deliverChapterAdd()).toBeNull();
  });
});
