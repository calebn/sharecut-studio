import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import { PART_FILES } from "./deliverFixture";
import { ExportedFiles } from "./ExportedFiles";
import type { ExportedFile } from "./exportedFileModel";

const files: ExportedFile[] = [
  {
    id: "episode.wav",
    name: "episode.wav",
    kind: "audio",
    label: "Master",
    bytes: 1024,
    current: true,
    href: "/api/export/files/episode.wav?ticket=canonical",
  },
  {
    id: "opaque:a#1",
    name: "broadcast.mp3",
    kind: "audio",
    label: "Broadcast (-23 LUFS) · MP3",
    bytes: 512,
    current: false,
    href: "/api/export/files/opaque%3Aa%231?ticket=ticket-Broadcast",
  },
  {
    id: "episode.chapters.json",
    name: "episode.chapters.json",
    kind: "chapters",
    label: "Chapters",
    bytes: 128,
    current: false,
    href: "/api/export/files/episode.chapters.json?ticket=chapters",
  },
];

describe("ExportedFiles", () => {
  it("tells DAW sessions of one name apart by when they were exported here", () => {
    const at = new Date();
    at.setHours(0, 5, 0, 0);
    render(
      <ExportedFiles
        files={[at, new Date(2024, 11, 31, 19, 5)].map((time, index) => ({
          id: `daw-${index}/session-rpp.zip`,
          name: "session-rpp.zip",
          kind: "daw",
          label: "Editable DAW session",
          bytes: 128,
          current: true,
          exported_at: time.toISOString(),
        }))}
        access="reveal"
      />,
    );
    const [today, old] = screen.getAllByRole("listitem");
    expect(today).toHaveTextContent("Exported 12:05 AM");
    expect(old).toHaveTextContent("Exported Dec 31, 2024, 7:05 PM");
  });

  it("disables a download row without an address and says why", () => {
    const { href: _href, ...stale } = files[1]!;
    render(<ExportedFiles files={[stale]} access="download" />);
    const row = screen.getByRole("listitem");
    expect(within(row).queryByRole("link")).toBeNull();
    expect(within(row).getByRole("button")).toHaveAccessibleDescription(
      "Export again to download this file.",
    );
  });

  it("keeps every folder row without attributing stale audio to an edit", async () => {
    const { container } = render(
      <ExportedFiles files={files} access="download" grouped />,
    );
    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Master");
    expect(rows[0]).not.toHaveTextContent("out of date");
    expect(rows[0]).not.toHaveTextContent("Edited since export");
    expect(rows[1]).toHaveTextContent("Broadcast (-23 LUFS) · MP3");
    expect(rows[1]).toHaveTextContent("Export is out of date");
    expect(rows[1]).not.toHaveTextContent("Edited since export");
    expect(rows[2]).toHaveTextContent("Edited since export");
    expect(within(rows[1]!).getByRole("link")).toHaveAttribute(
      "href",
      "/api/export/files/opaque%3Aa%231?ticket=ticket-Broadcast",
    );
    expect(within(rows[1]!).getByRole("link")).toHaveAttribute(
      "download",
      "broadcast.mp3",
    );
    await expectNoA11yViolations(container);
  });

  it("reveals the exact stale audio row and retains an explicit label override", async () => {
    const onReveal = vi.fn();
    render(
      <ExportedFiles
        files={files}
        access="reveal"
        staleLabel="Saved earlier"
        onReveal={onReveal}
      />,
    );
    expect(screen.getAllByText("Saved earlier")).toHaveLength(2);
    await userEvent.click(
      screen.getByRole("button", { name: /^Reveal broadcast.mp3,/ }),
    );
    expect(onReveal).toHaveBeenCalledWith(files[1]);
  });

  it("saves the chosen desktop export and keeps browser downloads unchanged", async () => {
    const onSaveCopy = vi.fn(async () => {});
    const desktop = render(
      <ExportedFiles files={files} access="reveal" onSaveCopy={onSaveCopy} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Save a copy of broadcast.mp3" }),
    );
    expect(onSaveCopy).toHaveBeenCalledExactlyOnceWith(files[1]);
    desktop.rerender(
      <ExportedFiles files={files} access="download" onSaveCopy={onSaveCopy} />,
    );
    expect(screen.queryByRole("button", { name: /Save a copy/ })).toBeNull();
    expect(
      screen.getByRole("link", { name: /^Download broadcast.mp3,/ }),
    ).toBeVisible();
  });

  it("groups Part files under one heading per label without repeating the label in a row", async () => {
    const { container } = render(
      <ExportedFiles
        files={PART_FILES}
        access="download"
        grouped="label"
        staleLabel="Export is out of date"
      />,
    );
    const headings = screen.getAllByRole("heading", { level: 4 });
    expect(headings.map((h) => h.textContent)).toEqual([
      "Part 1 · 12:00–24:30",
      "Part 2 · 31:10–58:45",
    ]);
    const first = screen.getByRole("group", { name: "Part 1 · 12:00–24:30" });
    const rows = within(first).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    for (const row of rows) {
      expect(row).not.toHaveTextContent("Part 1 ·");
      expect(row).toHaveTextContent("Export is out of date");
    }
    const second = screen.getByRole("group", { name: "Part 2 · 31:10–58:45" });
    expect(second).not.toHaveTextContent("Export is out of date");
    expect(screen.getAllByText(/^The master is large/)).toHaveLength(1);
    await expectNoA11yViolations(container);
  });
});

it("reports a started download", async () => {
  const onStarted = vi.fn();
  render(
    <ExportedFiles files={files} access="download" onStarted={onStarted} />,
  );
  const link = screen.getByRole("link", { name: /^Download episode.wav,/ });
  link.addEventListener("click", (event) => event.preventDefault());
  await userEvent.click(link);
  expect(onStarted).toHaveBeenCalledOnce();
});
