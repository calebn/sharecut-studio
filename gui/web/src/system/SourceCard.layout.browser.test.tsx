import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { SessionGroup } from "./SessionGroup";
import { SourceCard } from "./SourceCard";
import { StatusList } from "./StatusList";
import { StatusRow } from "./StatusRow";

afterEach(cleanup);

const LONG = "Q".repeat(120);
const noop = () => {};

it("keeps long names, file names and causes inside a 320 px Prepare list", async () => {
  await page.viewport(320, 800);
  render(
    <div style={{ padding: "var(--space-5)" }}>
      <SessionGroup title={LONG} people={2} takes={3} duration="14:20">
        <SourceCard
          state="ready"
          index={1}
          name={LONG}
          fileName={`${LONG}.wav`}
          audioTime="5:11 of audio"
          onName={noop}
          onHear={noop}
          onSplit={noop}
          canSplit
          onRemove={noop}
        />
        <SourceCard
          state="failed"
          index={2}
          name="Maya"
          fileName={`${LONG}.wav`}
          cause={LONG}
          onName={noop}
          onRemove={noop}
          onRetry={noop}
          onDetails={noop}
        />
      </SessionGroup>
      <StatusList label="Getting ready">
        <StatusRow state="failed" title={LONG} detail={LONG} />
      </StatusList>
    </div>,
  );
  await document.fonts.ready;
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
});
