import { runPointerCommand } from "../../commands/pointer";
import { useCommand } from "../../ui/useCommand";
import { EmptySessionView } from "./EmptySessionView";
import type { AudioDrop } from "./useAudioDrop";

export type EmptySessionProps = {
  drop: AudioDrop;
  phone?: boolean;
};

export function EmptySession({
  drop: { over, fileCount, handlers },
  phone = false,
}: EmptySessionProps) {
  const record = useCommand("stage.record");
  return (
    <EmptySessionView
      over={over}
      phone={phone}
      fileCount={fileCount}
      {...handlers}
      onImport={() => runPointerCommand("media.import", {})}
      recordDisabledReason={record.enabled ? undefined : record.whenReason}
      onRecord={() => runPointerCommand("stage.record")}
    />
  );
}
