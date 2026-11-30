import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { rememberFrozenReview } from "../../frozenReview";
import { useFrozenReviewSync } from "../../hooks/useFrozenReviewSync";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { useDaw } from "../../state/useDaw";
import { minimalProject } from "../../test/fixtures";
import { stubMatchMedia } from "../../test/matchMedia";
import { _resetCoachTipsForTests } from "../../utils/coachTip";
import { resetEditStakesForTests } from "../../utils/editStakes";
import { StageFrame } from "./StageFrame";

vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadGuestAttention: vi.fn(async () => ({ pending: 0, conflicts: [] })),
}));

/**
 * What App mounts for a guest link: the bootstrap has already said the link is
 * a published copy, then DawProvider hydrates in an effect and DawApp runs
 * useFrozenReviewSync. The very first announcement must already be the
 * published sentence (#4848).
 */

const TOKEN = "frozenFirst";
const PUBLISHED = "You can comment on this published copy. The host decides.";
const LIVE = "You can comment and suggest cuts. The host decides.";

function Shell() {
  const projectPath = useDaw((s) => s.projectPath);
  useFrozenReviewSync(projectPath);
  return (
    <StageFrame>
      {() => (
        <>
          <p>stage body</p>
        </>
      )}
    </StageFrame>
  );
}

function mount(token = TOKEN) {
  return render(
    <DawProvider
      projectPath={`share:${token}`}
      initialProject={minimalProject()}
      guestMode="comment"
      shareCapabilities={["view", "play", "comment"]}
    >
      <Shell />
    </DawProvider>,
  );
}

/** Every distinct announcement the status region was given, in order. */
function recordAnnouncements() {
  const heard: string[] = [];
  const stop = useDawStore.subscribe((s, prev) => {
    if (
      s.statusAnnouncementSeq !== prev.statusAnnouncementSeq &&
      s.statusAnnouncement
    )
      heard.push(s.statusAnnouncement);
  });
  return { heard, stop };
}

beforeEach(() => {
  localStorage.clear();
  _resetCoachTipsForTests();
  resetEditStakesForTests();
  stubMatchMedia(false);
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate("/tmp/frozen-first/episode.sharecut", null);
  useDawStore.setState({
    frozenReview: false,
    guestMode: null,
    statusAnnouncement: "",
  });
});

afterEach(() => {
  rememberFrozenReview(TOKEN, false);
  rememberFrozenReview("liveFirst", false);
});

describe("a Commenter's first visit through the real DawProvider", () => {
  it("announces the published sentence first on a frozen link, never the live one", () => {
    rememberFrozenReview(TOKEN, true);
    const { heard, stop } = recordAnnouncements();
    mount();
    stop();
    expect(heard[0]).toBe(PUBLISHED);
    expect(heard).not.toContain(LIVE);
    expect(screen.getByRole("note")).toHaveTextContent(PUBLISHED);
  });

  it("guard: marks the published key seen on dismiss, not the live one", async () => {
    rememberFrozenReview(TOKEN, true);
    mount();
    await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(
      localStorage.getItem("sharecut.roleHintSeen.publishedCommenter"),
    ).toBe("1");
    expect(localStorage.getItem("sharecut.roleHintSeen.commenter")).toBeNull();
  });

  it("control: a live Commenter is told the live sentence, under the live key", async () => {
    rememberFrozenReview(TOKEN, true);
    const { heard, stop } = recordAnnouncements();
    mount("liveFirst");
    stop();
    expect(heard[0]).toBe(LIVE);
    expect(heard).not.toContain(PUBLISHED);
    await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(localStorage.getItem("sharecut.roleHintSeen.commenter")).toBe("1");
    expect(
      localStorage.getItem("sharecut.roleHintSeen.publishedCommenter"),
    ).toBeNull();
  });
});
