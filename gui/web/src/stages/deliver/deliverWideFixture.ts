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

export function resetDeliverView(
  patch: Partial<typeof INITIAL_VIEW> = {},
): void {
  useDawStore.setState({ deliverView: { ...INITIAL_VIEW, ...patch } });
}

export function seedDeliverView(
  open: OutputId = "episode",
  patch: Partial<typeof INITIAL_VIEW> = {},
): void {
  resetDeliverView({ open, ...patch });
}

export const TRANSCRIPT_OPEN = {
  expanded: { transcript: true, daw: false },
} as const;

export function showOutput(id: OutputId): void {
  const view = useDawStore.getState().deliverView;
  if (view.open === id && view.pageOpen && view.personOpened) return;
  act(() =>
    useDawStore.getState().setDeliverView({
      open: id,
      pageOpen: true,
      personOpened: true,
      fromFeed: false,
      origin: null,
    }),
  );
}

export const bench = () =>
  within(screen.getByRole("region", { name: "Output" }));

export const foot = () =>
  within(screen.getByRole("region", { name: "Export" }));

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
