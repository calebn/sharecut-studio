import { describe, expect, it } from "vitest";
import type { VersionProblem } from "../api";
import {
  DESKTOP_TOOLS_MISSING_TITLE,
  TOOLS_GUIDE,
  TOOLS_GUIDE_LABEL,
  TOOLS_MISSING_DESKTOP_DETAIL,
  TOOLS_MISSING_REINSTALL_DETAIL,
  TOOLS_MISSING_TITLE,
  TOOLS_WRONG_VERSION_TITLE,
  toolsMissingCopy,
} from "./unsupported";

const UNSUPPORTED_PROBLEM: VersionProblem = {
  kind: "unsupported",
  found: { ffmpeg: "8.0.1", ffprobe: null },
  needed: "9.0.2",
};

const MISMATCH_PROBLEM: VersionProblem = {
  kind: "mismatch",
  found: { ffmpeg: "9.0.2", ffprobe: "9.1.0" },
  needed: "9.0.2",
};

describe("toolsMissingCopy", () => {
  it("returns desktop recovery copy with no guide link and ignores versionProblem", () => {
    expect(toolsMissingCopy({ desktop: true })).toEqual({
      title: DESKTOP_TOOLS_MISSING_TITLE,
      detail: TOOLS_MISSING_DESKTOP_DETAIL,
      guideUrl: null,
    });
    expect(
      toolsMissingCopy({
        desktop: true,
        versionProblem: UNSUPPORTED_PROBLEM,
      }),
    ).toEqual({
      title: DESKTOP_TOOLS_MISSING_TITLE,
      detail: TOOLS_MISSING_DESKTOP_DETAIL,
      guideUrl: null,
    });
  });

  it("returns browser/source missing-tools copy with the setup guide link", () => {
    expect(toolsMissingCopy({ desktop: false, onPhone: false })).toEqual({
      title: TOOLS_MISSING_TITLE,
      detail: TOOLS_MISSING_REINSTALL_DETAIL,
      guideUrl: TOOLS_GUIDE,
    });
    expect(TOOLS_GUIDE_LABEL).toBe("Setup guide for the audio tools");
  });

  it("returns browser/source compatible-version copy with the setup guide link", () => {
    expect(
      toolsMissingCopy({
        desktop: false,
        onPhone: false,
        versionProblem: UNSUPPORTED_PROBLEM,
      }),
    ).toEqual({
      title: TOOLS_WRONG_VERSION_TITLE,
      detail:
        "This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
      guideUrl: TOOLS_GUIDE,
    });
    expect(
      toolsMissingCopy({
        desktop: false,
        onPhone: false,
        versionProblem: MISMATCH_PROBLEM,
      }),
    ).toEqual({
      title: TOOLS_WRONG_VERSION_TITLE,
      detail:
        "FFmpeg 9.0.2 and FFprobe 9.1.0 don't match. ShareCut needs a matching pair, 9.0.2 or a later 9.x.",
      guideUrl: TOOLS_GUIDE,
    });
  });

  it("returns iPhone missing-tools copy without the setup guide link", () => {
    expect(toolsMissingCopy({ desktop: false, onPhone: true })).toEqual({
      title: TOOLS_MISSING_TITLE,
      detail: TOOLS_MISSING_REINSTALL_DETAIL,
      guideUrl: null,
    });
  });

  it("returns iPhone compatible-version copy without the setup guide link", () => {
    expect(
      toolsMissingCopy({
        desktop: false,
        onPhone: true,
        versionProblem: UNSUPPORTED_PROBLEM,
      }),
    ).toEqual({
      title: TOOLS_WRONG_VERSION_TITLE,
      detail:
        "This app build has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
      guideUrl: null,
    });
  });
});
