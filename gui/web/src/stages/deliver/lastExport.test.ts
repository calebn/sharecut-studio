import { describe, expect, it } from "vitest";
import type { DeliverFiles } from "./deliverFiles";
import type { ExportArchive, ExportedFile } from "./exportedFileModel";
import { formatLastExportAge, lastExportSummaryOf } from "./lastExport";

const NOW = Date.parse("2026-06-01T14:00:00Z");

const EPISODE_MP3: ExportedFile = {
  id: "ep.mp3",
  name: "ep.mp3",
  kind: "audio",
  label: "Listening file",
  bytes: 5_000_000,
  current: true,
  href: "/dl/ep.mp3",
};

const EPISODE_WAV: ExportedFile = {
  id: "ep.wav",
  name: "ep.wav",
  kind: "audio",
  label: "Lossless master",
  bytes: 50_000_000,
  current: false,
  href: "/dl/ep.wav",
};

const CLIP_WAV: ExportedFile = {
  id: "clips/cold-open.wav",
  name: "cold-open.wav",
  kind: "audio",
  label: "Clip",
  bytes: 1_000_000,
  current: true,
  href: "/dl/cold-open.wav",
};

const ARCHIVE: ExportArchive = {
  name: "ep-export.zip",
  count: 2,
  bytes: 55_000_000,
  href: "/dl/ep-export.zip",
};

describe("formatLastExportAge", () => {
  it("formats compact relative ages and clamps negative clock skew", () => {
    expect(formatLastExportAge("2026-06-01T14:05:00Z", NOW)).toBe("just now");
    expect(formatLastExportAge("2026-06-01T13:59:15Z", NOW)).toBe("just now");
    expect(formatLastExportAge("2026-06-01T13:45:00Z", NOW)).toBe("15 min ago");
    expect(formatLastExportAge("2026-06-01T12:00:00Z", NOW)).toBe("2 h ago");
    expect(formatLastExportAge("2026-05-31T14:00:00Z", NOW)).toBe("1 day ago");
    expect(formatLastExportAge("2026-05-29T14:00:00Z", NOW)).toBe("3 days ago");
  });

  it("returns null for an invalid timestamp", () => {
    expect(formatLastExportAge("not-a-timestamp", NOW)).toBeNull();
  });
});

describe("lastExportSummaryOf", () => {
  const twoHoursAgo = "2026-06-01T12:00:00Z";

  it("returns null when files, timestamp, or canonical audio are missing", () => {
    expect(lastExportSummaryOf(undefined, NOW)).toBeNull();
    expect(
      lastExportSummaryOf(
        {
          files: [EPISODE_MP3],
          archive: null,
          access: "reveal",
          lastExportedAt: null,
        },
        NOW,
      ),
    ).toBeNull();
    expect(
      lastExportSummaryOf(
        {
          files: [EPISODE_MP3],
          archive: null,
          access: "reveal",
          lastExportedAt: "bad",
        },
        NOW,
      ),
    ).toBeNull();
    expect(
      lastExportSummaryOf(
        {
          files: [
            CLIP_WAV,
            {
              id: "ep.srt",
              name: "ep.srt",
              kind: "transcript",
              label: "Captions",
              bytes: 200,
              current: true,
            },
          ],
          archive: null,
          access: "reveal",
          lastExportedAt: twoHoursAgo,
        },
        NOW,
      ),
    ).toBeNull();
  });

  it("returns done + Reveal for current desktop audio", () => {
    const files: DeliverFiles = {
      files: [EPISODE_WAV, EPISODE_MP3, CLIP_WAV],
      archive: null,
      access: "reveal",
      lastExportedAt: twoHoursAgo,
    };
    expect(lastExportSummaryOf(files, NOW)).toEqual({
      state: "done",
      title: "Last export 2 h ago",
      action: { kind: "reveal", file: EPISODE_MP3, label: "Reveal" },
    });
  });

  it("returns needs-you + Reveal for stale desktop audio", () => {
    const files: DeliverFiles = {
      files: [EPISODE_WAV, CLIP_WAV],
      archive: null,
      access: "reveal",
      lastExportedAt: twoHoursAgo,
    };
    expect(lastExportSummaryOf(files, NOW)).toEqual({
      state: "needs-you",
      title: "Last export 2 h ago",
      detail: "Edited since export",
      action: { kind: "reveal", file: EPISODE_WAV, label: "Reveal" },
    });
  });

  it("returns done + Download all for current browser audio with an archive", () => {
    const files: DeliverFiles = {
      files: [EPISODE_MP3],
      archive: ARCHIVE,
      access: "download",
      lastExportedAt: twoHoursAgo,
    };
    expect(lastExportSummaryOf(files, NOW)).toEqual({
      state: "done",
      title: "Last export 2 h ago",
      action: { kind: "archive", archive: ARCHIVE, label: "Download all" },
    });
  });

  it("falls back to Download for stale browser audio even when archive is null", () => {
    const files: DeliverFiles = {
      files: [EPISODE_WAV],
      archive: null,
      access: "download",
      lastExportedAt: twoHoursAgo,
    };
    expect(lastExportSummaryOf(files, NOW)).toEqual({
      state: "needs-you",
      title: "Last export 2 h ago",
      detail: "Edited since export",
      action: { kind: "download", file: EPISODE_WAV, label: "Download" },
    });
  });
});
