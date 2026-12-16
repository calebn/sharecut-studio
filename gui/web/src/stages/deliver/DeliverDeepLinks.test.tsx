import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { runPointerCommand } from "../../commands/pointer";
import { registerDawCommands } from "../../commands/register";
import { fixRoute } from "../../stage/hosts/deliverModel";
import { useDawStore } from "../../state/dawStore";
import { chapterTargetId } from "../../state/deliverLinks";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { DawSession } from "./DawSession";
import { DeliverStage } from "./DeliverStage";
import { CHAPTERS, CLIPS, TOTAL } from "./deliverFixture";
import {
  feedDataOf,
  resetDeliverView,
  WIDE_PATH,
  wideProps,
} from "./deliverWideFixture";
import { PENDING } from "./feedFixture";
import { KEY } from "./feedLogic";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadDawFormats: vi.fn().mockResolvedValue({
    rpp: null,
    aaf: null,
    sesx: null,
  }),
}));

function setupWide(
  extra: Partial<Parameters<typeof DeliverStage>[0]> = {},
  guestMode: string | null = null,
) {
  useDawStore.getState().hydrate(
    WIDE_PATH,
    minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: TOTAL,
      chapters: CHAPTERS.map((c) => ({ time: c.at, title: c.title })),
    }),
  );
  useDawStore.setState({ stage: "deliver", guestMode });
  return render(
    <DeliverStage
      {...wideProps({
        dawSession: (
          <DawSession
            projectPath={WIDE_PATH}
            files={{
              files: [],
              archive: null,
              folder: null,
              lastExportedAt: null,
              access: "reveal",
            }}
            fileLoad="ready"
            reload={vi.fn()}
            filesRunning={false}
          />
        ),
        ...extra,
      })}
    />,
  );
}

describe("Deliver deep links and wide back chip", () => {
  beforeEach(() => {
    localStorage.clear();
    clearRegisteredCommands();
    registerDawCommands();
    resetDeliverView();
    stubViewportShell("desktop");
  });

  afterEach(() => {
    clearRegisteredCommands();
    vi.restoreAllMocks();
  });

  it("shows ‹ Back to Edit chip on wide deep links from Edit and clears it on bench switch", async () => {
    setupWide();
    act(() => {
      runPointerCommand("stage.deliver", {
        output: "chapters",
        item: chapterTargetId(CHAPTERS[1]!.at, CHAPTERS[1]!.title),
        from: "edit",
      });
    });

    const chip = await screen.findByRole("button", { name: "Back to Edit" });
    expect(chip).toHaveTextContent("‹ Back to Edit");
    expect(screen.getByDisplayValue(CHAPTERS[1]!.title)).toHaveFocus();

    await userEvent.click(
      screen.getByRole("button", { name: /^Episode file/ }),
    );
    expect(screen.queryByRole("button", { name: "Back to Edit" })).toBeNull();
  });

  it("returns to Edit when clicking ‹ Back to Edit with Edit state preserved", async () => {
    setupWide();
    useDawStore.setState({
      selection: {
        kind: "chapter",
        id: CHAPTERS[0]!.title,
        time: CHAPTERS[0]!.at,
      },
    });
    act(() => {
      runPointerCommand("stage.deliver", {
        output: "chapters",
        item: chapterTargetId(CHAPTERS[0]!.at, CHAPTERS[0]!.title),
        from: "edit",
      });
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Back to Edit" }),
    );
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().deliverView.origin).toBeNull();
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: CHAPTERS[0]!.title,
      time: CHAPTERS[0]!.at,
    });
  });

  it("keeps origin on page-layout Edit -> deliver/feed -> Edit chapters -> Back", async () => {
    setupWide({ layout: "phone" });
    act(() => {
      runPointerCommand("stage.deliver", {
        output: "feed",
        from: "edit",
      });
    });
    expect(
      await screen.findByRole("button", { name: "Back to Edit" }),
    ).toBeInTheDocument();

    await userEvent.click(
      screen.getByRole("button", { name: "Edit chapters" }),
    );
    expect(
      await screen.findByRole("button", {
        name: "Back to Show notes and feed",
      }),
    ).toBeInTheDocument();

    await userEvent.click(
      screen.getByRole("button", { name: "Back to Show notes and feed" }),
    );
    expect(
      await screen.findByRole("button", { name: "Back to Edit" }),
    ).toBeInTheDocument();
  });

  it("shows That chapter was removed. under bench h2, clears selection, announces once, and clears on next action", async () => {
    const onSelectChapter = vi.fn();
    setupWide({ onSelectChapter, selectedChapterId: "ch-0" });
    act(() => {
      runPointerCommand("stage.deliver", {
        target: "deliver/chapters/999:DeletedChapter",
      });
    });

    const notice = await screen.findByText("That chapter was removed.");
    expect(notice).not.toHaveAttribute("role", "status");
    expect(onSelectChapter).toHaveBeenCalledWith(null);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "That chapter was removed.",
    );
    fireEvent.pointerDown(screen.getByRole("heading", { name: "Chapters" }));
    expect(screen.queryByText("That chapter was removed.")).toBeNull();
  });

  it("focuses an unapproved clip on deliver/clips/<id>, clears selection and announces when absent", async () => {
    const onSelectClip = vi.fn();
    setupWide({ onSelectClip });
    const unapproved = CLIPS.find((c) => !c.approved)!;
    act(() => {
      runPointerCommand("stage.deliver", {
        target: `deliver/clips/${unapproved.id}`,
      });
    });

    expect(await screen.findByDisplayValue(unapproved.title)).toHaveFocus();
    expect(onSelectClip).toHaveBeenCalledWith(unapproved.id);

    act(() => {
      runPointerCommand("stage.deliver", {
        target: "deliver/clips/missing-clip",
      });
    });
    expect(await screen.findByText("That clip was removed.")).toBeVisible();
    expect(onSelectClip).toHaveBeenLastCalledWith(null);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "That clip was removed.",
    );
  });

  it("focuses feed intro on deliver/feed/intro", async () => {
    setupWide({
      feed: {
        data: feedDataOf(PENDING),
        access: "host",
        onOpenSource: vi.fn(),
      },
    });
    act(() => {
      runPointerCommand("stage.deliver", { target: "deliver/feed/intro" });
    });

    const intro = await screen.findByRole("heading", {
      name: "Show notes and feed",
    });
    expect(intro).toBeInTheDocument();
    const introField = document.querySelector<HTMLElement>(
      `[data-field="${KEY.intro}"] .fd-value`,
    );
    expect(introField).toHaveFocus();
  });

  it("switches Range to Part and focuses In on deliver/episode/part", async () => {
    setupWide();
    act(() => {
      runPointerCommand("stage.deliver", { target: "deliver/episode/part" });
    });

    const partIn = await screen.findByRole("spinbutton", { name: "In" });
    expect(partIn).toHaveFocus();
  });

  it("expands Transcript on deliver/episode/transcript and DAW session on deliver/episode/daw", async () => {
    setupWide();
    act(() => {
      runPointerCommand("stage.deliver", {
        target: "deliver/episode/transcript",
      });
    });
    expect(
      await screen.findByRole("button", { name: "Export 2 files" }),
    ).toHaveFocus();

    act(() => {
      runPointerCommand("stage.deliver", { target: "deliver/episode/daw" });
    });
    expect(
      await screen.findByRole("combobox", { name: "DAW format" }),
    ).toHaveFocus();
  });

  it("blocks/redirects Viewer/Commenter deliver deep links to Review and falls back hidden Editor outputs", async () => {
    useDawStore
      .getState()
      .hydrate("share:viewer", minimalProject({ tracks: [sampleTrack()] }));
    useDawStore.setState({ stage: "edit", guestMode: "comment" });
    expect(
      await execute("stage.deliver", { target: "deliver/chapters/ch-0" }),
    ).toEqual({ status: "disabled", reason: "Not available on this link" });
    useDawStore.getState().openStage("deliver", {
      output: "chapters",
      item: "ch-0",
    });
    expect(useDawStore.getState().stage).toBe("review");

    useDawStore.setState({ stage: "edit", guestMode: "edit" });
    expect(
      await execute("stage.deliver", { target: "deliver/listen" }),
    ).toEqual({ status: "ok" });
    expect(useDawStore.getState().stage).toBe("deliver");
    expect(useDawStore.getState().deliverView.open).toBeNull();
    expect(fixRoute("deliver", "deliver/episode/part")).toEqual({
      kind: "stage",
      stage: "deliver",
      target: "deliver/episode/part",
    });
  });
});
