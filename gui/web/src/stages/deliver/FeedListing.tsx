import { useId } from "react";
import { formatBytes } from "../../models";
import { PersonAvatar } from "../../system/Person";
import type { FeedEdit, FeedView } from "../../types/feedView";
import type { ShowNoteBulletProposal } from "../../types/groundedCopy";
import { Button } from "../../ui";
import { chapterClock } from "../../utils/chapterRules";
import { chapterTitle } from "../../utils/chapterTitle";
import { formatDurationLabel } from "../../utils/time";
import {
  type EditControls,
  FactView,
  FeedValue,
  Mark,
  type OnEdit,
} from "./FeedValue";
import {
  audioLabel,
  colorIndexOf,
  creditRoleLabel,
  DRIFT_COPY,
  formatDate,
  isDrifted,
  isKnown,
  KEY,
  markOf,
  numberFact,
  plural,
  type SourceOwner,
  textFact,
} from "./feedLogic";

type Props = {
  view: FeedView;
  edit: EditControls;
  onEdit: OnEdit;
  onOpenSource: (owner: SourceOwner) => void;
  acceptedNotes?: readonly ShowNoteBulletProposal[];
};

function Badge({
  label,
  action,
  onClick,
}: {
  label: string;
  action: string;
  onClick: (() => void) | null;
}) {
  if (!onClick)
    return <span className="fd-badge fd-badge--static">{label}</span>;
  return (
    <button
      type="button"
      className="fd-badge"
      aria-label={`${label}. ${action}`}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

function SourceLink({
  label,
  onClick,
}: {
  label: string;
  onClick: () => void;
}) {
  return (
    <Button variant="link" className="fd-source" onClick={onClick}>
      {label}
    </Button>
  );
}

function Drift({
  detail,
  onKeep,
  onUseNew,
}: {
  detail: string | undefined;
  onKeep: (() => void) | null;
  onUseNew: (() => void) | null;
}) {
  return (
    <div className="fd-drift" role="group" aria-label={DRIFT_COPY} data-drift>
      <p>
        {DRIFT_COPY}.
        {detail ? <span className="fd-drift-detail"> {detail}</span> : null}
      </p>
      {onKeep && onUseNew ? (
        <div className="fd-drift-actions">
          <Button onClick={onKeep}>Keep mine</Button>
          <Button onClick={onUseNew}>Use new</Button>
        </div>
      ) : null}
    </div>
  );
}

export function FeedListing({
  view,
  edit,
  onEdit,
  onOpenSource,
  acceptedNotes = [],
}: Props) {
  const { item, sections } = view;
  const notes = textFact(item, KEY.notes);
  const locked = edit.locked === true;
  const open = (owner: SourceOwner) => () => onOpenSource(owner);
  const openUnlessLocked = (owner: SourceOwner) =>
    locked ? null : open(owner);
  const highlightsId = useId();
  const linksId = useId();
  const chaptersId = useId();
  const withId = useId();
  const highlights = acceptedNotes.filter((b) => b.kind === "bullet");
  const links = acceptedNotes.filter((b) => b.kind === "link_callout");
  const keepMine = (value: string): FeedEdit => ({
    op: "set",
    key: KEY.notes,
    value,
  });
  return (
    <article
      className="fd-listing"
      aria-label="How it will look in a podcast app"
    >
      <div className="fd-hero">
        <div className="fd-art-cell">
          <FactView
            fact={sections.art}
            pending={({ why }) => (
              <div className="fd-art fd-art--empty">
                <span className="fd-pending">{why}</span>
              </div>
            )}
          >
            {(art, source) => (
              <>
                <img className="fd-art" src={art.src} alt={art.alt} />
                {markOf(source) ? <Mark text={markOf(source) ?? ""} /> : null}
              </>
            )}
          </FactView>
        </div>
        <div className="fd-head">
          <h3 className="fd-title">
            <FeedValue
              field={KEY.title}
              fact={textFact(item, KEY.title)}
              edit={edit}
              onEdit={onEdit}
            />
          </h3>
          <p className="fd-meta">
            <FactView
              fact={textFact(view.channel, KEY.showTitle)}
              pending={() => null}
            >
              {(title) => <span>{title}</span>}
            </FactView>
            <FactView fact={textFact(item, KEY.published)}>
              {(iso) => <span>{formatDate(iso)}</span>}
            </FactView>
            <FactView
              fact={numberFact(item, KEY.duration)}
              pending={() => null}
            >
              {(seconds) => <span>{formatDurationLabel(seconds)}</span>}
            </FactView>
          </p>
          <div className="fd-badges">
            <FactView fact={sections.transcripts}>
              {(files) => (
                <Badge
                  label={`Transcript ${files.map((f) => f.format).join(" · ")}`}
                  action="Open transcript"
                  onClick={openUnlessLocked("transcript")}
                />
              )}
            </FactView>
            <FactView fact={sections.soundbites}>
              {(bites) => (
                <Badge
                  label={plural(bites.length, "soundbite")}
                  action="Open clips"
                  onClick={openUnlessLocked("clips")}
                />
              )}
            </FactView>
          </div>
        </div>
      </div>

      <div className="fd-notes">
        {isKnown(notes) ? (
          <>
            <FeedValue
              field={KEY.notes}
              fact={notes}
              edit={edit}
              onEdit={onEdit}
            />
            {isDrifted(item[KEY.notes]) ? (
              <Drift
                detail={view.driftDetail?.[KEY.notes]}
                onKeep={locked ? null : () => onEdit(keepMine(notes.value))}
                onUseNew={
                  locked
                    ? null
                    : () =>
                        onEdit(
                          { op: "unset", key: KEY.notes },
                          {
                            message: "Your notes are back to auto.",
                            edit: keepMine(notes.value),
                          },
                        )
                }
              />
            ) : null}
          </>
        ) : (
          <>
            <FeedValue
              field={KEY.intro}
              fact={textFact(item, KEY.intro)}
              edit={edit}
              onEdit={onEdit}
            />
            {highlights.length > 0 ? (
              <div
                className="fd-block"
                role="group"
                aria-labelledby={highlightsId}
              >
                <h4 id={highlightsId} className="fd-label">
                  Highlights
                </h4>
                <ul className="fd-chapters">
                  {highlights.map((bullet) => (
                    <li key={bullet.id}>
                      <span className="fd-time">{bullet.clock}</span>
                      {bullet.text}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            {links.length > 0 ? (
              <div className="fd-block" role="group" aria-labelledby={linksId}>
                <h4 id={linksId} className="fd-label">
                  Links mentioned
                </h4>
                <ul className="fd-chapters">
                  {links.map((bullet) => (
                    <li key={bullet.id}>
                      <span className="fd-time">{bullet.clock}</span>
                      {bullet.text}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            <div className="fd-block" role="group" aria-labelledby={chaptersId}>
              <div className="fd-block-head fd-block-head--inline">
                <h4 id={chaptersId} className="fd-label">
                  {isKnown(sections.chapters)
                    ? plural(sections.chapters.value.length, "chapter")
                    : "Chapters"}
                </h4>
                {!locked && isKnown(sections.chapters) ? (
                  <>
                    <span className="fd-block-sep" aria-hidden="true">
                      ·
                    </span>
                    <SourceLink
                      label="Edit chapters"
                      onClick={open("chapters")}
                    />
                  </>
                ) : null}
              </div>
              <FactView fact={sections.chapters}>
                {(chapters) => (
                  <ol className="fd-chapters">
                    {chapters.map((chapter, index) => {
                      const title = chapterTitle(chapter.title);
                      return (
                        <li key={`${index}:${chapter.at}`}>
                          <span className="fd-time">
                            {chapterClock(chapter.at)}
                          </span>
                          {title || (
                            <span className="fd-chapter-untitled">
                              Untitled chapter
                            </span>
                          )}
                        </li>
                      );
                    })}
                  </ol>
                )}
              </FactView>
            </div>
            <div className="fd-block" role="group" aria-labelledby={withId}>
              <div className="fd-block-head">
                <h4 id={withId} className="fd-label">
                  With
                </h4>
                {!locked && isKnown(sections.credits) ? (
                  <SourceLink
                    label="Edit speakers"
                    onClick={open("speakers")}
                  />
                ) : null}
              </div>
              <FactView fact={sections.credits}>
                {(credits) => (
                  <ul className="fd-people">
                    {credits.map((credit) => (
                      <li key={credit.name} className="fd-person">
                        <PersonAvatar
                          person={{
                            name: credit.name,
                            colorIndex: colorIndexOf(credit.name),
                          }}
                          size={28}
                        />
                        <span className="fd-person-name">{credit.name}</span>
                        <span className="fd-person-role">
                          {creditRoleLabel(credit.role)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </FactView>
            </div>
          </>
        )}
      </div>

      <dl className="fd-facts">
        <div className="fd-fact">
          <dt>Hosting address</dt>
          <dd>
            <FeedValue
              field={KEY.hosting}
              fact={textFact(item, KEY.hosting)}
              edit={edit}
              onEdit={onEdit}
            />
          </dd>
        </div>
        <div className="fd-fact">
          <dt>Audio file</dt>
          <dd>
            <FactView fact={sections.audio}>
              {(audio) => (
                <span>
                  {audioLabel(audio.mime)} · {formatBytes(audio.bytes)}
                </span>
              )}
            </FactView>
          </dd>
        </div>
        <div className="fd-fact">
          <dt>Episode ID</dt>
          <dd>
            <FactView fact={textFact(item, KEY.guid)}>
              {(_, source) => (
                <span>
                  {source.kind === "minted"
                    ? `Assigned ${formatDate(source.at)}. It never changes.`
                    : null}
                </span>
              )}
            </FactView>
          </dd>
        </div>
      </dl>
    </article>
  );
}
