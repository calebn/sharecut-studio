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
  findings: { severity: Finding["severity"]; message: string }[];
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
    platform: f.severity === "info" ? "Apple" : null,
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

  it.each(WITH_FINDINGS)("$name prints the clock of a chapter", (c) => {
    for (const finding of c.findings) {
      const clock = /\d+(?::\d\d)+/.exec(finding.message)?.[0];
      if (!clock) continue;
      expect(c.chapters.map((chapter) => chapterClock(chapter.at))).toContain(
        clock,
      );
    }
  });
});
