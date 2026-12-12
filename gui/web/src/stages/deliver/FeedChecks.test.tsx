import { readFileSync } from "node:fs";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Finding } from "../../types/feedView";
import { chapterClock } from "../../utils/chapterRules";
import { FeedChecks } from "./FeedChecks";

type Case = {
  name: string;
  chapters: { at: number; title: string }[];
  findings: {
    severity: Finding["severity"];
    platform: Finding["platform"];
    message: string;
    at: number;
  }[];
};

const GOLDEN = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/feed/chapter_checks.json`,
    "utf8",
  ),
) as { cases: Case[] };

const WITH_FINDINGS = GOLDEN.cases.filter((c) => c.findings.length > 0);

function findingsOf(c: Case): Finding[] {
  return c.findings.map((f) => ({
    key: "item.chapters",
    severity: f.severity,
    platform: f.platform,
    message: f.message,
    fix: null,
  }));
}

function open(c: Case, props: { readOnly?: boolean; withSource?: boolean }) {
  const onOpenSource = vi.fn();
  render(
    <FeedChecks
      findings={findingsOf(c)}
      summary="things left"
      onFix={vi.fn()}
      readOnly={props.readOnly}
      onOpenSource={props.withSource === false ? undefined : onOpenSource}
    />,
  );
  return onOpenSource;
}

describe("FeedChecks chapter findings", () => {
  it.each([
    0,
    7.4,
    null,
    undefined,
    Number.NaN,
    Number.POSITIVE_INFINITY,
    "7.4" as unknown as number,
  ])("passes only a finite chapter target (%s)", async (chapterAt) => {
    const onOpenSource = vi.fn();
    render(
      <FeedChecks
        findings={[
          {
            key: "item.chapters",
            severity: "warn",
            platform: null,
            message: "Untitled",
            fix: null,
            chapterAt,
          },
        ]}
        summary="one"
        onFix={vi.fn()}
        onOpenSource={onOpenSource}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", {
        name: "Edit chapters: Untitled",
        hidden: true,
      }),
    );
    if (typeof chapterAt === "number" && Number.isFinite(chapterAt))
      expect(onOpenSource).toHaveBeenCalledWith("chapters", chapterAt);
    else expect(onOpenSource).toHaveBeenCalledWith("chapters");
  });

  it.each(WITH_FINDINGS)(
    "$name offers Edit chapters per finding",
    async (c) => {
      const onOpenSource = open(c, {});
      const buttons = screen.getAllByRole("button", { hidden: true });
      expect(buttons).toHaveLength(c.findings.length);
      for (const finding of c.findings) {
        expect(
          screen.getByRole("button", {
            name: `Edit chapters: ${finding.message}`,
            hidden: true,
          }),
        ).toHaveTextContent("Edit chapters");
      }
      const first = buttons[0];
      if (!first) throw new Error("no button");
      await userEvent.click(first);
      expect(onOpenSource).toHaveBeenCalledTimes(1);
      expect(onOpenSource).toHaveBeenCalledWith("chapters");
    },
  );

  it.each(WITH_FINDINGS)("$name hides the button when read only", (c) => {
    open(c, { readOnly: true });
    expect(screen.queryAllByRole("button", { hidden: true })).toHaveLength(0);
  });

  it.each(WITH_FINDINGS)("$name hides the button without a handler", (c) => {
    open(c, { withSource: false });
    expect(screen.queryAllByRole("button", { hidden: true })).toHaveLength(0);
  });

  it.each(WITH_FINDINGS)("$name prints the clock of its group", async (c) => {
    open(c, {});
    await userEvent.click(screen.getByText("Checks"));
    for (const row of c.findings) {
      const finding = screen.getByText(row.message, { exact: true });
      expect(finding).toBeVisible();
      expect(finding).toHaveTextContent(row.message);
      const renderedText = finding.textContent ?? "";
      const clock = /\d+(?::\d{2})+/.exec(renderedText)?.[0];
      if (c.name === "long title") {
        expect(clock).toBeUndefined();
        expect(renderedText).toBe(row.message);
      } else {
        expect(clock).toBe(chapterClock(row.at));
      }
    }
  });

  it("shows the fix button and no Edit chapters when the finding has a fix", () => {
    const onOpenSource = vi.fn();
    render(
      <FeedChecks
        findings={[
          {
            key: "item.chapters",
            severity: "warn",
            platform: null,
            message: "A chapter at 5:12 has no title",
            fix: { kind: "command", command: "export_episode" },
          },
        ]}
        summary="1 to fix"
        onFix={vi.fn()}
        onOpenSource={onOpenSource}
      />,
    );
    expect(
      screen.getByRole("button", { name: /^Export episode/, hidden: true }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Edit chapters/, hidden: true }),
    ).toBeNull();
  });

  it("offers no Edit chapters on a fix-less finding for another key", () => {
    render(
      <FeedChecks
        findings={[
          {
            key: "item.title",
            severity: "info",
            platform: "Spotify",
            message: "Spotify shows only the first 100 characters of a title.",
            fix: null,
          },
        ]}
        summary="All clear"
        onFix={vi.fn()}
        onOpenSource={vi.fn()}
      />,
    );
    expect(
      screen.queryByRole("button", { name: /^Edit chapters/, hidden: true }),
    ).toBeNull();
  });
});
