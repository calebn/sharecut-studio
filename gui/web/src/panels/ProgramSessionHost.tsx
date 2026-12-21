import { useProgramSession } from "../hooks/useProgramSession";

export function ProgramSessionHost({
  hostPath,
}: {
  readonly hostPath: string;
}) {
  useProgramSession(hostPath);
  return null;
}
