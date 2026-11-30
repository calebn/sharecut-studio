import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { ScrubField } from "../../system/ScrubField";
import { StatusRow } from "../../system/StatusRow";
import { SystemIcon } from "../../system/SystemIcon";
import { useFocusRescue } from "../../system/useFocusRescue";
import {
  Button,
  Menu,
  MenuItem,
  SegmentedControl,
  ToggleButton,
} from "../../ui";
import { LanguagePicker } from "./LanguagePicker";

type ScrubParam = {
  kind: "scrub";
  id: string;
  label: string;
  /** One line shown while the field has focus, and read with it. */
  help: string;
  value: number;
  defaultValue: number;
  min: number;
  max: number;
  step: number;
  /** Singular and plural, so the spoken value is plain: "4 seconds". */
  unit: readonly [singular: string, plural: string];
};

type LanguageParam = {
  kind: "language";
  id: string;
  label: string;
  help: string;
  value: string;
  defaultValue: string;
  options: readonly { value: string; label: string }[];
  note?: string;
};

type StepParam = ScrubParam | LanguageParam;

export type AdvancedStep = {
  id: string;
  /** Plain name: "Fill gaps from the recorder's noise gate". */
  name: string;
  /** Last result line: "12 gaps filled". */
  result?: string;
  /** Only optional steps get a switch. */
  optional: boolean;
  enabled: boolean;
  params: readonly StepParam[];
  /** What the step does, in a line, under its switch. */
  help?: string;
  /** A choice that belongs to the person, not to this project. */
  personal?: PersonalSetting;
};

type PersonalSetting = {
  label: string;
  on: boolean;
  /** Where it is saved and what it leaves alone. */
  note: string;
};

export type AdvancedGroup = {
  id: string;
  title: string;
  steps: readonly AdvancedStep[];
};

type RunningStep = {
  title: string;
  detail?: string;
  progress?: number;
};

export type AdvancedStepsProps = {
  groups: readonly AdvancedGroup[];
  /** The step whose settings show. Without it the list shows. */
  selectedId?: string;
  running?: RunningStep;
  onSelect: (id: string) => void;
  onBack: () => void;
  onToggle: (id: string, enabled: boolean) => void;
  onParam: (stepId: string, paramId: string, value: number | string) => void;
  /** The person's own choice for a step (saved on this computer). */
  onPersonal?: (stepId: string, on: boolean) => void;
  onReset: (stepId: string, paramId: string) => void;
  onRunFromHere: (id: string) => void;
  runDisabledReason?: string;
  onCancel: () => void;
};

const BUSY = "Steps cannot change while one is running.";
const SESSION_SCOPE =
  "These switches affect runs started here for this episode until ShareCut restarts. After a restart, the steps return to their defaults. Use Skip in the plan to change one run.";

function clampedValue(param: ScrubParam): number {
  const value = Number.isFinite(param.value) ? param.value : param.defaultValue;
  return Math.min(param.max, Math.max(param.min, value));
}

function unitFor(param: ScrubParam, value: number): string {
  const [one, many] = param.unit;
  return value === 1 ? one : many;
}

function Help({
  id,
  note = false,
  children,
}: {
  id: string;
  note?: boolean;
  children: ReactNode;
}) {
  return (
    <p id={id} className={note ? "sys-adv-help sys-adv-note" : "sys-adv-help"}>
      {children}
    </p>
  );
}

type FieldProps = {
  stepId: string;
  param: StepParam;
  off: boolean;
  /** Set while a step runs: the visible line that says why nothing changes. */
  busyId?: string;
  onParam: AdvancedStepsProps["onParam"];
  onReset: AdvancedStepsProps["onReset"];
};

function ParamField({
  stepId,
  param,
  off,
  busyId,
  onParam,
  onReset,
}: FieldProps) {
  const id = useId();
  const helpId = `${id}-help`;
  const noteId = `${id}-note`;
  const hasNote = param.kind === "language" && Boolean(param.note);
  const describedBy = [helpId, hasNote ? noteId : null, busyId]
    .filter(Boolean)
    .join(" ");
  const field = useRef<HTMLDivElement>(null);
  useFocusRescue(
    field,
    () => () =>
      field.current?.querySelector<HTMLElement>("input, [role='spinbutton']"),
  );
  if (param.kind === "scrub") {
    const shown = clampedValue(param);
    return (
      <div ref={field} className="sys-adv-field">
        <div className="sys-adv-field-head">
          <p className="sys-adv-label" aria-hidden="true">
            {param.label}
          </p>
        </div>
        <ScrubField
          variant="track"
          label={param.label}
          describedBy={describedBy}
          value={shown}
          unit={unitFor(param, shown)}
          min={param.min}
          max={param.max}
          step={param.step}
          defaultValue={param.defaultValue}
          readOnly={off || Boolean(busyId)}
          onCommit={(next) => {
            if (next === param.defaultValue) onReset(stepId, param.id);
            else onParam(stepId, param.id, next);
          }}
        />
        <Help id={helpId}>{param.help}</Help>
      </div>
    );
  }
  const changed = param.value !== param.defaultValue;
  return (
    <div ref={field} className="sys-adv-field">
      <div className="sys-adv-field-head">
        <label className="sys-adv-label" htmlFor={id}>
          {param.label}
        </label>
        {changed ? (
          <button
            type="button"
            className="sys-adv-reset"
            aria-label={`Reset to default: ${param.label}`}
            disabled={off}
            aria-disabled={busyId ? true : undefined}
            aria-describedby={busyId}
            onClick={() => {
              if (!busyId) onReset(stepId, param.id);
            }}
          >
            <span className="sys-adv-reset-dot" aria-hidden="true" />
          </button>
        ) : null}
      </div>
      <LanguagePicker
        id={id}
        options={param.options}
        value={param.value}
        disabled={off}
        locked={Boolean(busyId)}
        describedBy={describedBy}
        onChoose={(value) => {
          if (!busyId) onParam(stepId, param.id, value);
        }}
      />
      <Help id={helpId}>{param.help}</Help>
      {param.note ? (
        <Help id={noteId} note>
          {param.note}
        </Help>
      ) : null}
    </div>
  );
}

function PersonalField({
  stepId,
  setting,
  onPersonal,
}: {
  stepId: string;
  setting: PersonalSetting;
  onPersonal: AdvancedStepsProps["onPersonal"];
}) {
  const id = useId();
  return (
    <div className="sys-adv-field">
      <div className="sys-adv-field-head">
        <p className="sys-adv-label" aria-hidden="true">
          {setting.label}
        </p>
      </div>
      <SegmentedControl label={setting.label} describedBy={id}>
        {(["Off", "On"] as const).map((option) => (
          <ToggleButton
            key={option}
            quiet
            pressed={setting.on === (option === "On")}
            onClick={() => onPersonal?.(stepId, option === "On")}
          >
            {option}
          </ToggleButton>
        ))}
      </SegmentedControl>
      <Help id={id}>{setting.note}</Help>
    </div>
  );
}

type SwitchProps = {
  name: string;
  checked: boolean;
  locked: boolean;
  reasonId: string;
  onChange: (checked: boolean) => void;
};

function StepSwitch({
  name,
  checked,
  locked,
  reasonId,
  onChange,
}: SwitchProps) {
  return (
    <input
      type="checkbox"
      role="switch"
      className="sys-adv-switch"
      aria-label={name}
      checked={checked}
      aria-checked={checked}
      aria-disabled={locked || undefined}
      aria-describedby={locked ? reasonId : undefined}
      onChange={(event) => {
        if (!locked) onChange(event.target.checked);
      }}
    />
  );
}

/**
 * The full step list behind "Advanced", and one step's settings in the same
 * panel. The list has no heading of its own: the sheet's title names it.
 * Choosing a step moves focus to its heading; Back to steps returns it to the
 * row that opened it. Settings commit on change, with no Apply. Only
 * the steps the Getting ready rows stand for are listed.
 */
export function AdvancedSteps({
  groups,
  selectedId,
  running,
  onSelect,
  onBack,
  onToggle,
  onParam,
  onPersonal,
  onReset,
  onRunFromHere,
  runDisabledReason,
  onCancel,
}: AdvancedStepsProps) {
  const idPrefix = useId();
  const reasonId = useId();
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const rows = useRef(new Map<string, HTMLButtonElement>());
  const heading = useRef<HTMLHeadingElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const shown = useRef(selectedId);
  const locked = running !== undefined;
  const steps = groups.flatMap((group) => group.steps);
  const selected = steps.find((step) => step.id === selectedId);

  useEffect(() => {
    if (shown.current === selectedId) return;
    const before = shown.current;
    shown.current = selectedId;
    if (selectedId) heading.current?.focus();
    else if (before) rows.current.get(before)?.focus();
  }, [selectedId]);

  useFocusRescue(root, (target) =>
    target.closest(".sys-adv-running")
      ? () =>
          heading.current ??
          root.current?.querySelector<HTMLElement>(".sys-adv-open") ??
          root.current
      : () => null,
  );

  const status = running ? (
    <div className="sys-adv-running">
      <StatusRow
        state="running"
        title={running.title}
        detail={running.detail}
        progress={running.progress}
        action={{ label: "Cancel", onAction: onCancel }}
      />
      <p id={reasonId} className="sys-adv-reason">
        {BUSY}
      </p>
    </div>
  ) : null;

  if (selected) {
    const off = selected.optional && !selected.enabled;
    return (
      <div ref={root} className="sys-adv" tabIndex={-1}>
        <div className="sys-adv-bar">
          <Button onClick={onBack}>
            <SystemIcon name="chevron-left" size={16} />
            Back to steps
          </Button>
        </div>
        {status}
        <h2 ref={heading} tabIndex={-1} className="sys-adv-title">
          {selected.name}
        </h2>
        {selected.result ? (
          <p className="sys-adv-result">{selected.result}</p>
        ) : null}
        {selected.optional ? (
          <label className="sys-adv-toggle">
            <StepSwitch
              name={selected.name}
              checked={selected.enabled}
              locked={locked}
              reasonId={reasonId}
              onChange={(on) => onToggle(selected.id, on)}
            />
            <span>{selected.enabled ? "On" : "Off"}</span>
          </label>
        ) : null}
        {selected.help ? (
          <p className="sys-adv-result">{selected.help}</p>
        ) : null}
        {selected.personal ? (
          <PersonalField
            stepId={selected.id}
            setting={selected.personal}
            onPersonal={onPersonal}
          />
        ) : null}
        {selected.params.length === 0 ? (
          selected.help || selected.personal ? null : (
            <p className="sys-adv-result">Nothing to adjust for this step.</p>
          )
        ) : (
          <div className="sys-adv-fields">
            {selected.params.map((param) => (
              <ParamField
                key={param.id}
                stepId={selected.id}
                param={param}
                off={off}
                busyId={locked ? reasonId : undefined}
                onParam={onParam}
                onReset={onReset}
              />
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div ref={root} className="sys-adv" tabIndex={-1}>
      <p className="sys-adv-result">{SESSION_SCOPE}</p>
      {status}
      {groups.map((group) => (
        <section
          key={group.id}
          className="sys-adv-group"
          aria-labelledby={`${idPrefix}-${group.id}`}
        >
          <h3 id={`${idPrefix}-${group.id}`} className="sys-adv-group-title">
            {group.title}
          </h3>
          <ul className="sys-adv-list">
            {group.steps.map((step) => (
              <li key={step.id} className="sys-adv-row">
                <button
                  type="button"
                  className="sys-adv-open"
                  ref={(node) => {
                    if (node) rows.current.set(step.id, node);
                    else rows.current.delete(step.id);
                  }}
                  onClick={() => onSelect(step.id)}
                >
                  <span className="sys-status-title">{step.name}</span>
                  <span className="sys-status-detail">
                    {step.optional && !step.enabled
                      ? "Off"
                      : (step.result ?? "Not run yet")}
                  </span>
                  <span className="sys-adv-chevron" aria-hidden="true">
                    <SystemIcon name="chevron-down" size={16} />
                  </span>
                </button>
                {step.optional ? (
                  <StepSwitch
                    name={step.name}
                    checked={step.enabled}
                    locked={locked}
                    reasonId={reasonId}
                    onChange={(on) => onToggle(step.id, on)}
                  />
                ) : null}
                <Menu
                  open={menuFor === step.id}
                  onOpenChange={(open) => setMenuFor(open ? step.id : null)}
                  label={`More for ${step.name}`}
                  className="ui-menu-root sys-menu"
                  trigger={(props) => (
                    <Button {...props} aria-label={`More for ${step.name}`}>
                      <SystemIcon name="ellipsis" size={16} />
                    </Button>
                  )}
                >
                  <MenuItem
                    disabledReason={locked ? BUSY : runDisabledReason}
                    onSelect={() => {
                      setMenuFor(null);
                      onRunFromHere(step.id);
                    }}
                  >
                    Run again from here
                  </MenuItem>
                </Menu>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
