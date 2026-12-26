const ENV_NAME =
  /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b|\$\{?[A-Za-z_]\w*\}?|%[A-Za-z_]\w*%/;
const POSIX_PATH =
  /(?<![\w.)\]])(?:~|\.{1,2})?(?:\/[\w@~-]+(?:\.[\w@~-]+)*){3,}|(?<![\w.)\]])(?:~|\.{1,2})?(?:\/[\w@~-]+)+\.[A-Za-z0-9]{1,5}\b/g;
const WINDOWS_PATH =
  /\b[A-Za-z]:[\\/][^\s]*[^\s.,;:!?]|\\\\[\w.$-]+\\[^\s]*[^\s.,;:!?]/g;
const SNAKE_CODE = /\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/;
const UUID = /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/;

const NEXT_STEP = "Try again, or report a problem from Commands and shortcuts.";

const hasPath = (text: string) =>
  new RegExp(POSIX_PATH.source).test(text) ||
  new RegExp(WINDOWS_PATH.source).test(text);

const hasOtherInternals = (text: string) =>
  ENV_NAME.test(text) ||
  SNAKE_CODE.test(text) ||
  UUID.test(text) ||
  /\bTraceback\b/.test(text);

const carriesInternals = (text: string) =>
  hasPath(text) || hasOtherInternals(text);

/** A sentence whose only internal is a file path reads on with the path named "the file". */
const namePath = (text: string) =>
  text.replace(POSIX_PATH, "the file").replace(WINDOWS_PATH, "the file");

/**
 * A failure message safe to show. Sentences that carry an environment
 * variable name, a path, an id, a machine code or stack text are replaced:
 * a path alone becomes "the file", a first sentence keeps the words before
 * its colon, anything else goes. Later clean sentences stay, and when the
 * cause was lost with no next step left, the diagnostics step is added unless
 * `nextStep` is false.
 */
export function plainError(
  message: string,
  { nextStep = true }: { nextStep?: boolean } = {},
): string {
  if (!carriesInternals(message)) return message;
  // A machine code in parentheses repeats words the sentence already says.
  const said = message.replace(/ \([a-z]+(?:_[a-z]+)+\)/g, "");
  if (!carriesInternals(said)) return said;
  const sentences = said.split(/(?<=[.!?])\s+/);
  const kept: string[] = [];
  let changed = false;
  let advice = false;
  sentences.forEach((sentence, index) => {
    if (!carriesInternals(sentence)) {
      kept.push(sentence);
      advice ||= index > 0;
      return;
    }
    changed = true;
    const lead = index === 0 ? sentence.split(/:\s/, 1)[0] : "";
    if (lead && lead !== sentence && !carriesInternals(lead)) {
      kept.push(lead.replace(/[.:]$/, ""));
    } else if (!hasOtherInternals(sentence) && !/:\s/.test(sentence)) {
      kept.push(namePath(sentence));
    }
  });
  if (kept.length === 0) kept.push("Something went wrong");
  const text = kept
    .map((sentence) => sentence.replace(/^./, (c) => c.toUpperCase()))
    .map((sentence) => (/[.!?]$/.test(sentence) ? sentence : `${sentence}.`));
  if (changed && !advice && nextStep) text.push(NEXT_STEP);
  return text.join(" ");
}
