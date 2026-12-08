import type { ComponentProps, ReactNode } from "react";
import { useDawStore } from "../../state/dawStore";
import { StatusRow } from "../../system/StatusRow";
import type { DeliverFiles } from "./deliverFiles";
import { EpisodeFile } from "./EpisodeFile";
import { LastExportRow } from "./LastExportRow";

type Props = {
  episode: Omit<ComponentProps<typeof EpisodeFile>, "foot" | "children">;
  lastExport: ComponentProps<typeof LastExportRow> | null;
  /** The Transcript section, behind its row. */
  transcript: ReactNode;
  /** The Editable DAW session section, behind its row. */
  dawSession: ReactNode;
};

const hasKind = (files: DeliverFiles | undefined, kind: string) =>
  Boolean(files?.files.some((file) => file.kind === kind));

/**
 * The Episode file bench: the export settings and cause lines (Export itself
 * is in the rail foot), Last export, and Transcript and the DAW session as
 * rows that expand in place. Which rows are open is kept for the project.
 */
export function EpisodeBench({
  episode,
  lastExport,
  transcript,
  dawSession,
}: Props) {
  const expanded = useDawStore((s) => s.deliverView.expanded);
  const setDeliverView = useDawStore((s) => s.setDeliverView);
  const toggle = (key: keyof typeof expanded) => () =>
    setDeliverView({ expanded: { ...expanded, [key]: !expanded[key] } });
  const files = episode.files;
  return (
    <EpisodeFile {...episode} foot>
      {lastExport ? <LastExportRow {...lastExport} /> : null}
      {transcript ? (
        <StatusRow
          state={hasKind(files, "transcript") ? "done" : "queued"}
          title="Transcript"
          expanded={expanded.transcript}
          onToggle={toggle("transcript")}
        >
          {transcript}
        </StatusRow>
      ) : null}
      {dawSession ? (
        <StatusRow
          state={hasKind(files, "daw") ? "done" : "queued"}
          title="Editable DAW session"
          detail="Experimental"
          expanded={expanded.daw}
          onToggle={toggle("daw")}
        >
          {dawSession}
        </StatusRow>
      ) : null}
    </EpisodeFile>
  );
}
