import type { HistoryGroup } from "../../types/project";
import { Icon } from "../../ui";
import { tip } from "../../ui/tip";
import { agentDisplayName } from "../../utils/agentDisplayName";
import { relativeTime } from "../../utils/relativeTime";

const TIME_TITLE = new Intl.DateTimeFormat(undefined, {
  dateStyle: "full",
  timeStyle: "medium",
});

export type HistoryRowModel = {
  group: HistoryGroup;
  index: number;
  key: string;
  label: string;
  root: boolean;
  undone: boolean;
};

/** Who made a step, when it was not the host: their assistant, a guest, or the assistant on a guest's link. */
function stepWriter({ agent, guest }: HistoryGroup): string | null {
  if (agent == null) return guest ?? null;
  const assistant = agentDisplayName(agent);
  return guest ? `${assistant} for ${guest}` : assistant;
}

export function HistoryRow({
  row,
  selected,
  here,
  marked,
  onFocus,
  onBlur,
  onPress,
}: {
  row: HistoryRowModel;
  selected: boolean;
  here: boolean;
  marked: boolean;
  onFocus: () => void;
  onBlur: () => void;
  onPress: () => void;
}) {
  const { group: g, index: i } = row;
  const rowClass = `history-row clickable${selected ? " selected" : ""}${row.undone ? " history-row--undone" : ""}`;
  const at = g.created_at ? new Date(g.created_at) : null;
  const age = at ? relativeTime(g.created_at ?? null, new Date()) : "";
  const writer = stepWriter(g);
  const rowBody = (
    <>
      <span className="history-kind" aria-hidden="true">
        {g.kind === "mutation" ? "⟳" : "•"}
      </span>
      <span className="history-title">
        <span className="history-label">{row.label}</span>
        {writer !== null ? (
          <span className="history-tag">by {writer}</span>
        ) : null}
        {row.undone ? <span className="history-tag">Undone</span> : null}
        {here ? (
          <span className="history-tag history-here">You are here</span>
        ) : null}
        {marked ? (
          <Icon
            name="bookmark"
            size={12}
            className="history-marker"
            label="Saved as a snapshot"
            {...tip({ text: "Saved as a snapshot", drawnOnly: true })}
          />
        ) : null}
      </span>
      {age && at ? (
        <time
          className="history-when"
          dateTime={at.toISOString()}
          {...tip(TIME_TITLE.format(at))}
        >
          {age}
        </time>
      ) : null}
    </>
  );
  return (
    <button
      data-history-index={i >= 0 ? i : undefined}
      data-history-key={row.key}
      onFocus={onFocus}
      onBlur={onBlur}
      type="button"
      className={rowClass}
      aria-current={here ? "step" : undefined}
      aria-pressed={here ? undefined : selected}
      onClick={onPress}
    >
      {rowBody}
    </button>
  );
}
