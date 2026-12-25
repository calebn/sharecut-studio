import { SystemIcon } from "../../system/SystemIcon";
import { hintOf, iconOf, verbOf } from "../../system/verbDisplay";
import { Button } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import { ArchiveLink } from "./ArchiveLink";
import type { AfterExport } from "./deliverFiles";

type Props = {
  exporting: boolean;
  failed?: boolean;
  blocker?: string;
  after?: AfterExport;
  showShortcut?: boolean;
  onExport: () => void;
};

export function ExportButton({
  exporting,
  failed = false,
  blocker,
  after,
  showShortcut = true,
  onExport,
}: Props) {
  const verb = verbOf("export");
  const reason = useDisabledReasonNote(exporting ? undefined : blocker);
  const label = failed
    ? "Try again"
    : after
      ? `${verb.label} again`
      : verb.label;
  return (
    <div className="dv-primary">
      {after ? <AfterExportPrimary after={after} busy={exporting} /> : null}
      <Button
        variant={after ? "default" : "primary"}
        className="dv-export"
        aria-label={failed ? "Try again to export" : undefined}
        disabledReason={exporting ? "Exporting now." : blocker}
        data-focus-key="export:run"
        data-focus-then="export:cancel export:primary export:run export:retry"
        {...reason.describedBy}
        tip={
          showShortcut && hintOf(verb)
            ? `${label}${hintOf(verb)}`
            : { text: label, drawnOnly: true }
        }
        onClick={onExport}
      >
        <SystemIcon name={iconOf("export")} size={18} />
        {label}
      </Button>
      {reason.note}
    </div>
  );
}

function AfterExportPrimary({
  after,
  busy,
}: {
  after: AfterExport;
  busy: boolean;
}) {
  switch (after.kind) {
    case "archive":
      return busy ? (
        <Button
          variant="primary"
          className="dv-export"
          disabledReason="Exporting now."
          data-focus-key="export:primary"
          data-focus-then="export:cancel export:run"
        >
          <SystemIcon name="download" size={18} />
          Download all
        </Button>
      ) : (
        <ArchiveLink
          archive={after.archive}
          className="primary dv-export"
          iconSize={18}
          focusKey="export:primary"
          focusThen="export:cancel export:run"
          onStarted={after.onStarted}
        />
      );
    case "reveal":
      return (
        <Button
          variant="primary"
          className="dv-export"
          disabledReason={busy ? "Exporting now." : undefined}
          data-focus-key="export:primary"
          data-focus-then="export:cancel export:run"
          onClick={() => after.onReveal?.(after.file)}
        >
          <SystemIcon name="folder-open" size={18} />
          Reveal in folder
        </Button>
      );
    default:
      return after satisfies never;
  }
}
