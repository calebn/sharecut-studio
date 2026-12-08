import { cleanup, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { defaultModelsWrapper } from "../../test/renderWithModels";
import { OUTPUT_IDS, type OutputId } from "../../types/stage";
import { DeliverStage } from "./DeliverStage";
import {
  DONE,
  exportedFilesOf,
  FAILED,
  LINK,
  NEVER,
  OPEN_FACTS,
  REQUEST,
  RUNNING,
} from "./deliverFixture";
import type { ExportState } from "./deliverLogic";
import { resetDeliverView, wideProps } from "./deliverWideFixture";
import { listenOf } from "./listenFixture";

const STATES: readonly [string, ExportState][] = [
  ["never exported", NEVER],
  ["exported", DONE],
  ["running", RUNNING],
  ["failed", FAILED],
  ["confirming", { phase: "confirming" }],
];

/** The button's text name; the role query below checks it against the real name. */
function textName(button: HTMLElement): string {
  const label = button.getAttribute("aria-label");
  if (label) return label;
  const copy = button.cloneNode(true) as HTMLElement;
  for (const hidden of copy.querySelectorAll('[aria-hidden="true"]'))
    hidden.remove();
  return (copy.textContent ?? "").replace(/\s+/g, " ").trim();
}

function namesOn(open: OutputId, exportState: ExportState): string[] {
  resetDeliverView({ open, openedBy: "person" });
  render(
    <DeliverStage
      {...wideProps({
        facts: OPEN_FACTS,
        exportState,
        files: exportedFilesOf(REQUEST),
        dawSession: <p>DAW session</p>,
        listen: listenOf({ url: LINK }),
        listenFacts: {
          kind: "made",
          version: "Rough cut",
          opened: false,
          networkOnly: false,
        },
      })}
    />,
    { wrapper: defaultModelsWrapper },
  );
  return screen.getAllByRole("button").map(textName);
}

beforeEach(() => {
  localStorage.clear();
});

describe("Deliver wide layout names", () => {
  for (const open of OUTPUT_IDS) {
    it.each(STATES)(
      `gives every button on the ${open} bench its own name (%s)`,
      (_, exportState) => {
        const names = namesOn(open, exportState);
        for (const name of new Set(names))
          expect(screen.getAllByRole("button", { name })).toHaveLength(1);
        cleanup();
        const repeated = names.filter((name, i) => names.indexOf(name) !== i);
        expect(repeated).toEqual([]);
        expect(names.every((name) => name.trim() !== "")).toBe(true);
        expect(names).toContain(
          open === "episode" ? "Transcript" : "Copy notes",
        );
      },
    );
  }
});
