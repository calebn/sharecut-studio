import { runPointerCommand } from "../../commands/pointer";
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
  return (
    <EmptySessionView
      over={over}
      phone={phone}
      fileCount={fileCount}
      {...handlers}
      onImport={() => runPointerCommand("media.import", {})}
      onRecord={() => runPointerCommand("stage.record")}
    />
  );
}
