import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { FeaturesContext } from "../../extensions/FeaturesContext";
import { FEATURE_SHARE_UI_MENU } from "../../extensions/features";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useRecordHostStore } from "../../record/hostStore";
import { useHostRoom } from "../../record/useHostRoom";
import { useDawStore } from "../../state/dawStore";
import { fakeExportServer } from "../../test/fakeExportServer";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import type { StageId } from "../../types/stage";
import { ExportFlowProvider } from "./exportFlow";
import { StageHost } from "./StageHost";
import { ShareFlowProvider } from "./shareFlow";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadHostRecordState: vi.fn(
    async () => useRecordHostStore.getState().snapshot,
  ),
}));
vi.mock("../edit/EditWorkspace", () => ({
  EditWorkspace: () => <div>edit workspace</div>,
}));

const HOST_PATH = "/tmp/stage-hosts/episode.sharecut";

function asHost(stage: StageId, tracks = [sampleTrack()]) {
  useDawStore.getState().hydrate(HOST_PATH, minimalProject({ tracks }));
  useDawStore.setState({ stage, guestMode: null });
}

function asGuest(stage: StageId, mode: "view" | "comment" | "edit") {
  useDawStore.getState().hydrate("share:abc", minimalProject());
  useDawStore.setState({ stage, guestMode: mode });
}

function HostRoom({ children }: { children: ReactNode }) {
  const room = useHostRoom({}, { hydrate: true });
  return <HostRoomProvider value={room}>{children}</HostRoomProvider>;
}

function mount(guestShare = false) {
  return render(
    <FeaturesContext.Provider
      value={{
        ready: true,
        manifest: { api_version: 1, features: [FEATURE_SHARE_UI_MENU] },
      }}
    >
      <ExportFlowProvider>
        <ShareFlowProvider>
          <HostRoom>
            <StageHost guestShare={guestShare} />
          </HostRoom>
        </ShareFlowProvider>
      </ExportFlowProvider>
    </FeaturesContext.Provider>,
  );
}

let server: ReturnType<typeof fakeExportServer>;

afterEach(() => {
  vi.unstubAllGlobals();
});

beforeEach(() => {
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  useRecordHostStore.setState({ snapshot: null });
  useDawStore.setState({ pipelineJob: null });
});

describe("StageHost gating", () => {
  it.each(["record", "prepare", "deliver"] as const)(
    "shows a Viewer link a Cover and no %s controls",
    (stage) => {
      asGuest(stage, "view");
      mount(true);
      expect(screen.getByText("This link can't open that")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
      expect(
        screen.queryByRole("group", { name: "Recording controls" }),
      ).toBeNull();
      expect(screen.queryByRole("list", { name: "Getting ready" })).toBeNull();
    },
  );

  it("shows loading, not the Cover, before the project and role are known", () => {
    useDawStore.setState({
      project: null,
      projectPath: "share:abc",
      guestMode: "view",
      stage: "edit",
    });
    const { container } = mount(true);
    expect(screen.queryByText("This link can't open that")).toBeNull();
    expect(container.querySelector("[aria-busy='true']")).not.toBeNull();
  });

  it("shows loading, not the Cover, when only the route says it is a link", () => {
    useDawStore.setState({
      project: null,
      projectPath: "share:abc",
      guestMode: null,
      stage: "edit",
    });
    const { container } = mount(true);
    expect(screen.queryByText("This link can't open that")).toBeNull();
    expect(container.querySelector("[aria-busy='true']")).not.toBeNull();
  });

  it("sends the Cover's button to the link's first allowed stage", async () => {
    asGuest("deliver", "comment");
    mount(true);
    await userEvent.click(screen.getByRole("button", { name: "Go to Review" }));
    expect(useDawStore.getState().stage).toBe("review");
  });

  it("lets an Editor link open Edit but not Prepare", () => {
    asGuest("edit", "edit");
    const { unmount } = mount(true);
    expect(screen.getByText("edit workspace")).toBeInTheDocument();
    unmount();
    asGuest("prepare", "edit");
    mount(true);
    expect(screen.getByText("This link can't open that")).toBeInTheDocument();
  });

  it("gives an Editor link the exported files and the Podcast listing in Deliver", async () => {
    const { READY } = await import("../../stages/deliver/feedFixture");
    const fetchMock = vi.fn(
      async (url: string) =>
        new Response(
          JSON.stringify(
            url.endsWith("/daw/export/files?after=")
              ? {
                  revision: "first",
                  files: [
                    {
                      id: "ep.mp3",
                      name: "ep.mp3",
                      kind: "audio",
                      label: "Listening file",
                      bytes: 1000,
                      current: true,
                    },
                  ],
                }
              : { view: READY, itemXml: "<item/>" },
          ),
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    asGuest("deliver", "edit");
    mount(true);
    expect(
      await screen.findByRole("button", { name: "Nobody asked the river" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Podcast listing")).toBeInTheDocument();
    expect(
      await screen.findByRole("link", { name: /^Download ep\.mp3/ }),
    ).toHaveAttribute("href", "/api/review/abc/daw/export/files/ep.mp3");
    expect(screen.queryByText("Episode file")).toBeNull();
    expect(screen.getByRole("button", { name: "Export" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/review/abc/feed",
      expect.anything(),
    );
  });

  it("opens every stage for the host", () => {
    for (const [stage, text] of [
      ["record", "Looking for a record room…"],
      ["prepare", "Help the transcriber"],
      ["edit", "edit workspace"],
      ["review", "Nothing to decide"],
      ["deliver", "Episode file"],
    ] as const) {
      asHost(stage);
      const { unmount } = mount();
      expect(screen.getAllByText(text)[0]).toBeInTheDocument();
      unmount();
    }
  });
});

describe("Review host", () => {
  it("gives the host the Queue alone", () => {
    asHost("review");
    mount();
    expect(
      screen.queryByRole("tablist", { name: "Review sections" }),
    ).toBeNull();
    expect(screen.getByRole("region", { name: "Decision" })).toBeVisible();
  });

  it("gives a guest the Queue alone", () => {
    asGuest("review", "comment");
    mount(true);
    expect(
      screen.queryByRole("tablist", { name: "Review sections" }),
    ).toBeNull();
    expect(screen.getByRole("region", { name: "Queue" })).toBeVisible();
    expect(screen.queryByRole("region", { name: "Decision" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Deliver" })).toBeNull();
  });

  it("puts the read-only Script under a guest's Player card, and shows none to the host", () => {
    useDawStore.getState().hydrate(
      "share:abc",
      minimalProject({
        transcript: {
          utterances: [
            {
              track_id: "t1",
              source_id: "s1",
              speaker: "Maya",
              start: 0,
              end: 0,
              text: "",
              words: [
                {
                  text: "Welcome",
                  start: 0,
                  end: 0,
                  timeline_start: 1,
                  timeline_end: 2,
                },
              ],
            },
          ],
        },
      }),
    );
    useDawStore.setState({ stage: "review", guestMode: "comment" });
    const { unmount } = mount(true);
    const script = screen.getByRole("button", { name: "Welcome" });
    const card = document.querySelector(".sys-player--expanded") as Element;
    expect(
      card.compareDocumentPosition(script) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    unmount();
    asHost("review");
    mount();
    expect(screen.queryByRole("button", { name: "Welcome" })).toBeNull();
    expect(
      screen.queryByRole("heading", { name: "Nothing to read yet" }),
    ).toBeNull();
  });

  it.each([
    [false, false],
    [true, true],
  ])(
    "with transcript_words %s a guest link shows the Script: %s",
    (words, shown) => {
      const project = minimalProject({
        transcript: {
          utterances: [
            {
              track_id: "t1",
              source_id: "s1",
              speaker: "Maya",
              start: 0,
              end: 0,
              text: "",
              ...(words
                ? {
                    words: [
                      {
                        text: "Welcome",
                        start: 0,
                        end: 0,
                        timeline_start: 1,
                        timeline_end: 2,
                      },
                    ],
                  }
                : {}),
            },
          ],
        },
      });
      project.meta.hydration = { transcript_words: words };
      useDawStore.getState().hydrate("share:abc", project);
      useDawStore.setState({ stage: "review", guestMode: "view" });
      mount(true);
      expect(screen.getByRole("region", { name: "Queue" })).toBeVisible();
      expect(document.querySelector(".stage-host-guest-script") !== null).toBe(
        shown,
      );
      expect(
        screen.queryByRole("heading", { name: "Nothing to read yet" }) !== null,
      ).toBe(false);
    },
  );
});

describe("Prepare host", () => {
  it("shows the import entry points and the Getting ready rows", () => {
    asHost("prepare");
    mount();
    expect(
      screen.getByRole("button", { name: /Import audio/ }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Record/ })).toBeInTheDocument();
    expect(
      screen.getByRole("list", { name: "Getting ready" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Advanced/ }),
    ).toBeInTheDocument();
  });

  it("starts the next project's Prepare stage fresh when the project is switched", async () => {
    asHost("prepare");
    mount();
    await userEvent.click(screen.getByRole("button", { name: /Advanced/ }));
    expect(
      await screen.findByRole("dialog", { name: "Advanced steps" }),
    ).toBeInTheDocument();
    act(() => {
      useDawStore
        .getState()
        .hydrate("/tmp/stage-hosts/other.sharecut", minimalProject());
      useDawStore.setState({ stage: "prepare", guestMode: null });
    });
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Advanced steps" }),
      ).toBeNull(),
    );
  });

  it("goes to Record from the record entry point", async () => {
    asHost("prepare");
    mount();
    await userEvent.click(screen.getByRole("button", { name: /^Record/ }));
    expect(useDawStore.getState().stage).toBe("record");
  });

  it("leaves the hand-off open, with a Start, while nothing has started", () => {
    asHost("prepare");
    mount();
    expect(screen.getByRole("button", { name: /Edit/ })).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(screen.queryByText("Still getting ready")).toBeNull();
    expect(screen.getAllByText("Not started").length).toBeGreaterThan(0);
  });

  it("offers the hand-off to Edit while it works, quietly, with its reason", () => {
    asHost("prepare");
    useDawStore.setState({
      pipelineJob: pipelineJobSnapshot({ status: "running" }),
    });
    mount();
    const handoff = screen.getByRole("button", { name: /Edit/ });
    expect(handoff).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("Still getting ready")).toBeInTheDocument();
  });

  it("hands off to Edit once everything is done", async () => {
    asHost("prepare");
    useDawStore.setState({
      project: minimalProject({
        tracks: [sampleTrack({ speaker: "Maya" })],
        transcript: {
          utterances: [
            {
              track_id: "host",
              speaker: "Maya",
              start: 0,
              end: 1,
              text: "Hello",
            },
          ],
        },
      }),
    });
    mount();
    await userEvent.click(screen.getByRole("button", { name: /Edit/ }));
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("shows only the two large tiles for a project with no tracks", () => {
    asHost("prepare", []);
    mount();
    expect(
      screen.getByRole("button", { name: /Import audio/ }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Getting ready" })).toBeNull();
  });

  it("keeps a skeleton while the project loads", () => {
    asHost("prepare");
    useDawStore.setState({ project: null });
    const { container } = mount();
    expect(container.querySelector("[aria-busy='true']")).not.toBeNull();
    expect(screen.queryByRole("list", { name: "Getting ready" })).toBeNull();
  });

  it("runs the bootstrap retry from the loading skeleton's Retry", async () => {
    vi.useFakeTimers();
    try {
      asHost("prepare");
      useDawStore.setState({ project: null });
      const onRetryLoad = vi.fn();
      render(<StageHost guestShare onRetryLoad={onRetryLoad} />);
      act(() => void vi.advanceTimersByTime(4000));
      vi.useRealTimers();
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      expect(onRetryLoad).toHaveBeenCalledOnce();
    } finally {
      vi.useRealTimers();
    }
  });

  const cause = { audience: "host", kind: "other" } as const;
  const shellFailure = (
    onRetry: () => void,
    extra: { trying?: boolean } = {},
  ) => ({ source: "shell" as const, cause, name: "Rosa", onRetry, ...extra });

  it("says the project could not load and retries", async () => {
    asHost("prepare");
    useDawStore.setState({ project: null });
    const onRetry = vi.fn();
    render(<StageHost loadFailure={shellFailure(onRetry)} />);
    expect(
      within(screen.getByRole("alert")).getByRole("heading"),
    ).toHaveTextContent("Could not load the project");
    expect(screen.getByRole("alert")).toHaveTextContent(
      `ShareCut couldn't open "Rosa". Try again. If it keeps happening, open Help and choose Report a problem.`,
    );
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("announces that the Review transcript did not load", () => {
    asHost("review");
    useDawStore.setState({ project: null });
    render(<StageHost loadFailure={shellFailure(vi.fn())} />);
    expect(
      within(screen.getByRole("alert")).getByRole("heading"),
    ).toHaveTextContent("The transcript didn't load");
  });

  it("covers a stage whose project is already open when the load failed", () => {
    asHost("prepare");
    render(<StageHost loadFailure={shellFailure(vi.fn())} />);
    expect(
      within(screen.getByRole("alert")).getByRole("button", {
        name: "Try again",
      }),
    ).toBeInTheDocument();
  });

  it("keeps the focused Try again button and the sentence in place while the retry runs", async () => {
    asHost("prepare");
    useDawStore.setState({ project: null });
    const onRetry = vi.fn();
    const failure = shellFailure(onRetry);
    const { rerender } = render(<StageHost loadFailure={failure} />);
    const retry = screen.getByRole("button", { name: "Try again" });
    const sentence = screen.getByRole("alert").querySelector(".sys-cover-text");
    const before = sentence?.textContent;
    retry.focus();
    await userEvent.click(retry);
    rerender(<StageHost loadFailure={{ ...failure, trying: true }} />);
    expect(onRetry).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Trying…" })).toBe(retry);
    expect(retry).toHaveFocus();
    expect(retry).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status")).toHaveTextContent("Trying again…");
    expect(
      screen.getByRole("alert").querySelector(".sys-cover-text")?.textContent,
    ).toBe(before);
  });
});

describe("Deliver host", () => {
  beforeEach(() => {
    server = fakeExportServer();
  });

  it("starts the export here, and shows the Listen link row and no Share section", async () => {
    asHost("deliver");
    mount();
    const exportButton = await screen.findByRole("button", { name: "Export" });
    await waitFor(() => expect(exportButton).toBeEnabled());
    await userEvent.click(exportButton);
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    expect(screen.getByRole("heading", { name: "Listen link" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Copy listen link" }),
    ).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Share" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Share a listen link" }),
    ).toBeNull();
    const { chrome } = useDawStore.getState();
    expect(chrome.exportRequested).toBe(false);
  });

  it("sends an open row to the stage that fixes it", async () => {
    asHost("deliver");
    useDawStore.getState().hydrate(
      HOST_PATH,
      minimalProject({
        tracks: [sampleTrack()],
        edit_impact: {
          ...minimalProject().edit_impact,
          pending_review_count: 2,
        },
      }),
    );
    mount();
    const readiness = screen.getByRole("region", {
      name: /left\. You can still export/,
    });
    expect(within(readiness).getAllByRole("listitem")).toHaveLength(7);
    expect(within(readiness).getByText("0 of 2")).toBeInTheDocument();
    await userEvent.click(
      within(readiness).getByRole("button", { name: "Review" }),
    );
    expect(useDawStore.getState().stage).toBe("review");
    expect(useDawStore.getState().reviewSection).toBe("queue");
  });

  it("hides the listen link when the share feature is off", () => {
    asHost("deliver");
    render(
      <FeaturesContext.Provider
        value={{ ready: true, manifest: { api_version: 1, features: [] } }}
      >
        <ExportFlowProvider>
          <ShareFlowProvider>
            <StageHost />
          </ShareFlowProvider>
        </ExportFlowProvider>
      </FeaturesContext.Provider>,
    );
    expect(
      screen.queryByRole("button", { name: "Share a listen link" }),
    ).toBeNull();
    expect(screen.queryByRole("heading", { name: "Share" })).toBeNull();
  });
});

describe("Record host", () => {
  it("looks for the room, then offers to create one", async () => {
    asHost("record");
    mount();
    expect(
      await screen.findByRole("button", { name: "Create record room" }),
    ).toBeInTheDocument();
  });

  it("mounts the Room view inside the shell for an open room", () => {
    asHost("record");
    useRecordHostStore.setState({
      snapshot: {
        session_id: "s",
        state: "recording",
        take_index: 0,
        recording_ms: 5000,
        participants: [],
        caps: { recorded: 0, producers: 0 },
      },
    });
    mount();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByRole("main")).toBeNull();
    expect(
      screen.getByRole("group", { name: "Recording controls" }),
    ).toBeInTheDocument();
  });
});
