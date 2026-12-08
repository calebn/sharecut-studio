import { act, screen, within } from "@testing-library/react";
import { vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import type { FeedView } from "../../types/feedView";
import type { OutputId } from "../../types/stage";
import type { DeliverStageProps } from "./DeliverStage";
import {
  CHAPTERS,
  CLEAR_FACTS,
  CLIPS,
  NEVER,
  SETTINGS,
  TOTAL,
} from "./deliverFixture";
import { READY } from "./feedFixture";
import { listenOf } from "./listenFixture";
import { transcriptOptions } from "./transcriptFixtures";
import type { FeedData } from "./useFeed";

export const WIDE_PATH = "/projects/field-notes.sharecut";

const INITIAL_VIEW = useDawStore.getState().deliverView;

/** Puts Deliver's view state back as a fresh project has it. */
export function resetDeliverView(
  patch: Partial<typeof INITIAL_VIEW> = {},
): void {
  useDawStore.setState({ deliverView: { ...INITIAL_VIEW, ...patch } });
}

/**
 * Opens one output in the wide layout before a render, as a person's pick
 * does. Call it after `hydrate`, which resets the view for a new path.
 */
export function seedDeliverView(
  open: OutputId = "episode",
  patch: Partial<typeof INITIAL_VIEW> = {},
): void {
  resetDeliverView({ open, openedBy: "person", ...patch });
}

/** The Episode file bench with its Transcript row expanded. */
export const TRANSCRIPT_OPEN = {
  expanded: { transcript: true, daw: false },
} as const;

/** Shows one output's bench mid-test, as a person's pick does. */
export function showOutput(id: OutputId): void {
  if (useDawStore.getState().deliverView.open === id) return;
  act(() =>
    useDawStore.getState().setDeliverView({ open: id, openedBy: "person" }),
  );
}

/** Queries inside the open output's bench. */
export const bench = () =>
  within(screen.getByRole("region", { name: "Output" }));

/** Queries inside the rail's Export foot. */
export const foot = () =>
  within(screen.getByRole("region", { name: "Export" }));

/** The rail's row control of one output, to open it as a person does. */
export function outputRow(id: OutputId): HTMLElement {
  const row = document.querySelector<HTMLElement>(
    `[data-output-row="${id}"] [data-row-control]`,
  );
  if (!row) throw new Error(`No ${id} row in the Deliver rail`);
  return row;
}

export function feedDataOf(view: FeedView | null = READY): FeedData {
  return {
    load: view ? "ready" : "loading",
    served: view ? { view, itemXml: "<item/>" } : null,
    request: undefined,
    problem: null,
    act: vi.fn(),
    refresh: vi.fn(),
    dismissProblem: vi.fn(),
  };
}

/** The body in the wide layout with every output present. */
export function wideProps(
  extra: Partial<DeliverStageProps> = {},
): DeliverStageProps {
  return {
    layout: "wide",
    projectPath: WIDE_PATH,
    facts: CLEAR_FACTS,
    total: TOTAL,
    initialSettings: SETTINGS,
    initialChapters: CHAPTERS,
    initialClips: CLIPS,
    saveTo: "Field Notes/export",
    exportState: NEVER,
    showPlayer: false,
    getPlayheadSec: () => 724,
    listen: listenOf({ url: null }),
    listenFacts: { kind: "none" },
    transcript: transcriptOptions(),
    feed: { data: feedDataOf(), access: "host", onOpenSource: vi.fn() },
    onFix: vi.fn(),
    onExport: vi.fn(),
    onCancel: vi.fn(),
    onPlayFrom: vi.fn(),
    onPlayClip: vi.fn(),
    onFindClips: vi.fn(),
    onOpenClipInEdit: vi.fn(),
    onOutputVerb: vi.fn(),
    exportOptions: { onExportAgain: vi.fn() },
    ...extra,
  };
}
