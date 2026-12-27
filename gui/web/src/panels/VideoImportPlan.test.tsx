import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { VideoCameraPreflightResponse } from "../api";
import type { FolderCamera } from "../hooks/videoIngestModel";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import { videoImportPlan } from "../test/videoIngestFixtures";
import { VideoImportPlan } from "./VideoImportPlan";

const onImport = vi.fn();
const onCancel = vi.fn();
const onHold = vi.fn();
const show = (
  plan: VideoCameraPreflightResponse,
  busy = false,
  camera?: string,
) =>
  render(
    <VideoImportPlan
      plan={plan}
      camera={camera}
      busy={busy}
      onImport={onImport}
      onCancel={onCancel}
      onHold={onHold}
    />,
  );
const card = () => screen.getByRole("group", { name: "Check before import" });
const file = first(videoImportPlan().files);

describe("VideoImportPlan", () => {
  it("lists the files, where each is kept and the space needed, then imports", async () => {
    const user = userEvent.setup();
    const { container } = show(
      videoImportPlan({
        files: [
          file,
          { ...file, path: "part2.mp4", storage_mode: "reference" },
          { ...file, path: "part3.mp4", storage_mode: "clone" },
          { ...file, path: "part4.mp4", copy_bytes: 0 },
        ],
        source_bytes: 8_000_000_000,
      }),
    );
    expect(card()).toHaveFocus();
    expect(card()).toHaveAccessibleDescription(
      "4 files, 8.0 GB. Needs 2.0 GB to copy and about 900 MB for previews. 50.0 GB is free. They become one camera.",
    );
    expect(
      screen.getByText(
        "cam-a.mp4 · 2.0 GB · 3840x2160 · 1:02:05 · copied into the project",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/part2.*stays where it is$/)).toBeInTheDocument();
    expect(screen.getByText(/part3.*no extra space$/)).toBeInTheDocument();
    expect(
      screen.getByText(/part4.*· in the project folder already$/),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);

    await user.click(screen.getByRole("button", { name: "Import 4 files" }));
    expect(onImport).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("offers no import while a file is refused, and says why", () => {
    show(
      videoImportPlan({
        ready: false,
        copy_bytes: 0,
        files: [
          file,
          { ...file, path: "odd.mov", refusal: "odd.mov can't be read." },
        ],
      }),
    );
    expect(screen.getByText("odd.mov can't be read.")).toBeInTheDocument();
    expect(card()).toHaveAccessibleDescription(
      /^1 file, .* Needs about 900 MB for previews\. .* Take the marked files out to import the rest\.$/,
    );
    expect(screen.queryByRole("button", { name: /^Import/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Close" })).toBeEnabled();
  });

  it("says when the disk is too full, and which camera gets the files", () => {
    const { unmount } = show(
      videoImportPlan({ ready: false, enough_space: false, free_bytes: 1e9 }),
    );
    expect(card()).toHaveAccessibleDescription(
      /Not enough disk space: it needs 2\.0 GB to copy .* 1\.0 GB is free\./,
    );
    unmount();
    const files = [file, { ...file, path: "cam-b.mp4" }];
    const two = show(videoImportPlan({ files }));
    expect(card()).toHaveAccessibleDescription(/They become one camera\.$/);
    two.unmount();
    show(videoImportPlan({ files, same_time: true }), false, "Host cam");
    expect(card()).toHaveAccessibleDescription(
      /Added to Host cam\. Some were recorded at the same time\. If they are two cameras, import one camera at a time\.$/,
    );
  });

  describe("for new people", () => {
    const added = (label: string, ...sourcePaths: string[]) => ({
      label,
      sourcePaths,
      followsTrackId: null,
    });
    const showPeople = (
      people: readonly FolderCamera[],
      plan: Partial<VideoCameraPreflightResponse> = {},
    ) =>
      render(
        <VideoImportPlan
          plan={videoImportPlan({ sound_bytes: 540_000_000, ...plan })}
          people={people}
          busy={false}
          onImport={onImport}
          onCancel={onCancel}
          onHold={onHold}
        />,
      );

    it("says who comes in with what, and what their sound takes", () => {
      const note = "ava.mkv has 2 sound tracks, and ShareCut uses number 2.";
      showPeople([added("Ava", "ava.mkv")], {
        files: [{ ...file, sound_note: note }],
      });
      expect(card()).toHaveAccessibleDescription(
        "1 file, 2.0 GB. Needs 2.0 GB to copy, 540 MB for sound, and about 900 MB for previews. 50.0 GB is free. Ava becomes a new person, with a track from the sound of this file and their camera beside it.",
      );
      expect(screen.getByText(note)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Add Ava" })).toBeEnabled();
    });

    it("asks about files of one person that ran at the same time", () => {
      showPeople([added("Ava", "a.mp4", "b.mp4")], { same_time: true });
      expect(card()).toHaveAccessibleDescription(
        /from the sound of these files and their camera beside it\. Some were recorded at the same time\. If they are two people, import one person at a time\.$/,
      );
    });

    it("adds several people at once, also beside cameras that follow a track", () => {
      const two = [added("Ava", "a.mp4"), added("Ben", "b.mp4")];
      const { unmount } = showPeople(two, { same_time: true });
      expect(card()).toHaveAccessibleDescription(
        /free\. Ava and Ben become new people\. Each gets a track with the sound of their own files, and their camera beside it\.$/,
      );
      expect(
        screen.getByRole("button", { name: "Add 2 people" }),
      ).toBeInTheDocument();
      unmount();
      showPeople([
        { label: "Cy", sourcePaths: ["c.mp4"], followsTrackId: "t-cy" },
        added("Ava", "a.mp4"),
      ]);
      expect(card()).toHaveAccessibleDescription(
        /Each person gets a camera of their own\. Ava becomes a new person,/,
      );
      expect(
        screen.getByRole("button", { name: "Import 2 cameras" }),
      ).toBeInTheDocument();
    });
  });

  it("takes the keyboard only when nothing else has it, and says when it goes", async () => {
    const user = userEvent.setup();
    const field = document.body.appendChild(document.createElement("input"));
    field.focus();
    const first = show(videoImportPlan());
    expect(field).toHaveFocus();
    expect(onHold).not.toHaveBeenCalled();
    first.unmount();
    field.remove();

    show(videoImportPlan());
    expect(card()).toHaveFocus();
    expect(onHold).toHaveBeenLastCalledWith(true);
    // The person moves on, for example while the import runs.
    await user.click(document.body);
    expect(onHold).toHaveBeenLastCalledWith(false);
  });

  it("says why the import can't run yet", () => {
    render(
      <VideoImportPlan
        plan={videoImportPlan()}
        busy={false}
        blocked="Choose at least one camera file."
        onImport={onImport}
        onCancel={onCancel}
        onHold={onHold}
      />,
    );
    const button = screen.getByRole("button", { name: "Import 1 file" });
    expect(button).toBeGated();
    expect(button).toHaveAccessibleDescription(
      "Choose at least one camera file.",
    );
  });

  it("waits while the import runs", () => {
    show(videoImportPlan(), true);
    expect(screen.getByRole("button", { name: "Working…" })).toBeGated();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeGated();
  });
});
