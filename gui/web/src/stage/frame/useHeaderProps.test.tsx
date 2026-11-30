import { act, renderHook } from "@testing-library/react";
import { type ReactNode, useEffect, useRef } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { rememberFrozenReview } from "../../frozenReview";
import { useFrozenReviewSync } from "../../hooks/useFrozenReviewSync";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { minimalProject } from "../../test/fixtures";
import { useHeaderProps } from "./useHeaderProps";

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore
    .getState()
    .hydrate("/tmp/header-props/episode.sharecut", minimalProject());
  useDawStore.setState({ guestMode: null });
  useDawStore.getState().setHelpDialogOpen(false);
});

describe("useHeaderProps Project menu", () => {
  it("opens Help on its three rows, not on the report step", () => {
    const { result } = renderHook(() => useHeaderProps());
    result.current.onMenuCommand?.("help");
    const { helpDialogOpen, helpDialogStep } = useDawStore.getState().chrome;
    expect(helpDialogOpen).toBe(true);
    expect(helpDialogStep).toBe("menu");
  });
});

describe("useHeaderProps title", () => {
  const project = () => {
    const base = minimalProject();
    return { ...base, meta: { ...base.meta, name: "Real name" } };
  };

  it("is the episode's name once the project is read", () => {
    useDawStore.getState().hydrate("/tmp/x.sharecut", project());
    const { result } = renderHook(() => useHeaderProps());
    expect(result.current.title).toBe("Real name");
    expect(result.current.loading).toBe(false);
  });

  const guestShell =
    (shareName: string | null) =>
    ({ children }: { children: ReactNode }) => (
      <DawProvider
        projectPath="share:tok"
        initialProject={null}
        guestMode="comment"
        shareCapabilities={["view"]}
        shareName={shareName}
      >
        {children}
      </DawProvider>
    );

  it("is the name the link answered with, for a guest, until the project is read", () => {
    const { result } = renderHook(() => useHeaderProps(), {
      wrapper: guestShell("From the link"),
    });
    expect(result.current.title).toBe("From the link");
    expect(result.current.loading).toBe(true);
  });

  it("is the link's name in the very first render, before the store is filled", () => {
    useDawStore.getState().hydrate("/tmp/host.sharecut", null);
    const titles: string[] = [];
    renderHook(
      () => {
        const props = useHeaderProps();
        titles.push(props.title);
        return props;
      },
      { wrapper: guestShell("From the link") },
    );
    expect(new Set(titles)).toEqual(new Set(["From the link"]));
  });

  it("is Episode for a guest with no name, and Project for a host", () => {
    const guest = renderHook(() => useHeaderProps(), {
      wrapper: guestShell(null),
    });
    expect(guest.result.current.title).toBe("Episode");
    guest.unmount();
    useDawStore.getState().hydrate("/tmp/host.sharecut", null);
    useDawStore.setState({ guestMode: null });
    const host = renderHook(() => useHeaderProps());
    expect(host.result.current.title).toBe("Project");
  });
});

describe("useHeaderProps role hint", () => {
  const SENTENCE = "You can comment and suggest cuts. The host decides.";

  beforeEach(() => {
    localStorage.clear();
    useDawStore.getState().announceStatus("");
  });

  const FROZEN_SENTENCE =
    "You can comment on this published copy. The host decides.";

  afterEach(() => rememberFrozenReview("tok", false));

  const asGuest = (
    guestMode: string,
    shareCapabilities: string[] | null,
    frozen: boolean,
  ) => {
    rememberFrozenReview("tok", frozen);
    useDawStore.setState({
      projectPath: "share:tok",
      guestMode,
      shareCapabilities,
    });
  };

  const asCommenter = (shareCapabilities: string[] | null, frozen = false) =>
    asGuest("comment", shareCapabilities, frozen);

  /** AppHeader's first commit says the hint from the props of that first render, before the flag reaches the store. */
  const mountAsFirstCommit = () =>
    renderHook(() => {
      const props = useHeaderProps();
      useFrozenReviewSync(useDawStore.getState().projectPath);
      const first = useRef(props);
      useEffect(() => first.current.guest?.hint?.onShown?.(), []);
      return props;
    });

  it("speaks the published-copy sentence when the flag reaches the store only after the first render", () => {
    asCommenter(["view"], true);
    mountAsFirstCommit();
    expect(useDawStore.getState().statusAnnouncement).toBe(FROZEN_SENTENCE);
  });

  it("speaks the live sentence on that first render for a live Commenter", () => {
    asCommenter(["view"], false);
    mountAsFirstCommit();
    expect(useDawStore.getState().statusAnnouncement).toBe(SENTENCE);
  });

  it("updates the bubble text without a second announcement when the link turns frozen later", () => {
    asCommenter(["view"], false);
    const { result } = mountAsFirstCommit();
    const seq = useDawStore.getState().statusAnnouncementSeq;
    act(() => rememberFrozenReview("tok", true));
    expect(result.current.guest?.hint?.text).toBe(FROZEN_SENTENCE);
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seq);
  });

  it("gives a frozen Commenter the published-copy sentence in the bubble and the dialog", () => {
    asCommenter(["view"], true);
    const { result } = renderHook(() => useHeaderProps());
    const hint = result.current.guest?.hint;
    expect(hint?.shown).toBe(true);
    expect(hint?.text).toBe(FROZEN_SENTENCE);
    expect(hint?.explanation ?? hint?.text).toBe(FROZEN_SENTENCE);
  });

  it("says the frozen Commenter's sentence through the status region", () => {
    asCommenter(["view"], true);
    const { result } = renderHook(() => useHeaderProps());
    act(() => result.current.guest?.hint?.onShown?.());
    expect(useDawStore.getState().statusAnnouncement).toBe(FROZEN_SENTENCE);
  });

  it("keeps a live Commenter's sentence in the bubble and the dialog", () => {
    asCommenter(["view"], false);
    const { result } = renderHook(() => useHeaderProps());
    const hint = result.current.guest?.hint;
    expect(hint?.text).toBe(SENTENCE);
    expect(hint?.explanation ?? hint?.text).toBe(SENTENCE);
  });

  it("keeps a frozen Viewer's sentence", () => {
    asGuest("view", ["view"], true);
    const { result } = renderHook(() => useHeaderProps());
    const hint = result.current.guest?.hint;
    expect(hint?.text).toBe("You can listen along. The host decides.");
    expect(hint?.explanation ?? hint?.text).toBe(
      "You can listen along. The host decides.",
    );
  });

  it("keeps an Editor's sentence even with frozenReview set", () => {
    asGuest("edit", ["edit"], true);
    const { result } = renderHook(() => useHeaderProps());
    expect(result.current.guest?.hint?.text).toBe(
      "Edit and comment. The host publishes.",
    );
  });

  it("offers no hint and writes no flag to a frozen guest reading the saved copy", () => {
    asCommenter(null, true);
    const { result } = renderHook(() => useHeaderProps());
    expect(result.current.guest?.hint).toBeUndefined();
    expect(localStorage.length).toBe(0);
  });

  it("says the role's sentence once through the status region, with no toast", () => {
    asCommenter(["view"]);
    const { result } = renderHook(() => useHeaderProps());
    const before = useDawStore.getState().statusAnnouncementSeq;
    act(() => result.current.guest?.hint?.onShown?.());
    const after = useDawStore.getState();
    expect(after.statusAnnouncement).toBe(SENTENCE);
    expect(after.statusAnnouncementSeq).toBe(before + 1);
    expect(after.feedbackToast).toBeNull();
  });

  it("names no role, offers no hint and writes no flag while the guest reads the saved copy", () => {
    asCommenter(null);
    const { result } = renderHook(() => useHeaderProps());
    expect(result.current.guest?.version).toBe("Shared link");
    expect(result.current.guest?.role).toBeUndefined();
    expect(result.current.guest?.hint).toBeUndefined();
    expect(localStorage.length).toBe(0);
  });

  it("is shown for the link's role once the server has answered", () => {
    asCommenter(null);
    const { result } = renderHook(() => useHeaderProps());
    expect(result.current.guest?.hint).toBeUndefined();
    act(() => asCommenter(["view"]));
    expect(result.current.guest?.role).toBe("commenter");
    expect(result.current.guest?.hint?.shown).toBe(true);
    expect(result.current.guest?.hint?.text).toBe(SENTENCE);
  });
});
