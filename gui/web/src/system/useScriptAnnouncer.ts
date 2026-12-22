import { useEffect, useRef, useState } from "react";

/** What the pane's one polite live region says: the selection and Find's status. */
export function useScriptAnnouncer({
  summary,
  dragging,
  selecting,
  selectionRefreshing,
  findStatus,
  findStatusKey,
}: {
  summary: string;
  dragging: boolean;
  selecting: boolean;
  selectionRefreshing: boolean;
  findStatus: string | undefined;
  findStatusKey: number | undefined;
}) {
  const [spoken, setSpoken] = useState("");
  const hadSelection = useRef(false);
  useEffect(() => {
    if (dragging || selecting || selectionRefreshing) return;
    if (summary !== "") {
      hadSelection.current = true;
      setSpoken(summary);
    } else if (hadSelection.current) {
      hadSelection.current = false;
      setSpoken("Selection cleared");
    }
  }, [summary, dragging, selecting, selectionRefreshing]);
  useEffect(() => {
    if (!findStatus) return;
    setSpoken((previous) =>
      previous === findStatus ? `${findStatus}\u00a0` : findStatus,
    );
  }, [findStatus, findStatusKey]);

  return spoken;
}
