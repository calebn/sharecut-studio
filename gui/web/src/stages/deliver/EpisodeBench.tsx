import type { ComponentProps, ReactNode } from "react";
import { useDawStore } from "../../state/dawStore";
import { StatusRow } from "../../system/StatusRow";
import type { DeliverFiles } from "./deliverFiles";
import { EpisodeFile } from "./EpisodeFile";
import { LastExportRow } from "./LastExportRow";

type Props = {
  episode: Omit<ComponentProps<typeof EpisodeFile>, "foot" | "children">;
  lastExport: ComponentProps<typeof LastExportRow> | null;
  transcript: ReactNode;
  dawSession: ReactNode;
};

const hasKind = (files: DeliverFiles | undefined, kind: string) =>
  Boolean(files?.files.some((file) => file.kind === kind));

/** A deep-link focus target inside Episode file. */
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
