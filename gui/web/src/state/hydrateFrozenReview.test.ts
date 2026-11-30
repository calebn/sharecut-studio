import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { rememberFrozenReview } from "../frozenReview";
import { minimalProject } from "../test/fixtures";
import { useDawStore } from "./dawStore";

/**
 * The store's `frozenReview` is written by `hydrate` itself, in the same
 * commit as `projectPath` and `guestMode` (#4848), so no reader sees a guest
 * whose published-copy status is still false.
 */

beforeEach(() => {
  useDawStore.setState({ frozenReview: false });
  useDawStore.getState().hydrate("/tmp/hydrate-frozen/a.sharecut", null);
});

afterEach(() => {
  rememberFrozenReview("tok", false);
  rememberFrozenReview("liveTok", false);
  rememberFrozenReview("unknownTok", false);
});

describe("hydrate writes frozenReview", () => {
  it("is true on the hydrate commit of a link the bootstrap said is a published copy", () => {
    rememberFrozenReview("tok", true);
    useDawStore
      .getState()
      .hydrate("share:tok", minimalProject(), "comment", ["view"], null, false);
    expect(useDawStore.getState().frozenReview).toBe(true);
  });

  it("is false for a live link, though another link is frozen", () => {
    rememberFrozenReview("tok", true);
    useDawStore
      .getState()
      .hydrate("share:liveTok", minimalProject(), "comment", ["view"]);
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("is false for a token the bootstrap never named", () => {
    useDawStore
      .getState()
      .hydrate("share:unknownTok", minimalProject(), "comment", ["view"]);
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("is false on the host", () => {
    rememberFrozenReview("tok", true);
    useDawStore.getState().hydrate("/tmp/hydrate-frozen/b.sharecut", null);
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("goes back to false when the session moves from a frozen link to the host", () => {
    rememberFrozenReview("tok", true);
    useDawStore
      .getState()
      .hydrate("share:tok", minimalProject(), "comment", ["view"]);
    useDawStore.getState().hydrate("/tmp/hydrate-frozen/b.sharecut", null);
    expect(useDawStore.getState().frozenReview).toBe(false);
  });

  it("is true again on a same-path hydrate of a frozen link", () => {
    rememberFrozenReview("tok", true);
    const hydrate = () =>
      useDawStore
        .getState()
        .hydrate("share:tok", minimalProject(), "comment", ["view"]);
    hydrate();
    useDawStore.setState({ frozenReview: false });
    hydrate();
    expect(useDawStore.getState().frozenReview).toBe(true);
  });
});
