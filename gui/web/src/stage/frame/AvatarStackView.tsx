import { type CSSProperties, useRef, useState } from "react";
import { presenceColorVar } from "../../presence/colors";
import type { PersonIdentity } from "../../presence/personIdentity";
import { PersonAvatar } from "../../system/Person";
import { RoleChip } from "../../system/RoleChip";
import { SystemIcon } from "../../system/SystemIcon";
import { STAGES } from "../../system/verbs";
import type { SessionClient } from "../../types/session";
import { REVIEW_ROLES } from "../../types/shares";
import { Avatar } from "../../ui/Avatar";
import { Menu, MenuItem, MenuSection } from "../../ui/Menu";
import { useMenuClose } from "../../ui/menuClose";
import { Pill } from "../../ui/Pill";
import { tip } from "../../ui/tip";
import { overflowLabel } from "../../utils/format";
import {
  cardLabel,
  cardTitle,
  cardWhere,
  leftCard,
  type PersonCard,
  type PresenceViewer,
  personCard,
} from "./personCard";

type Handlers = {
  onFollow: (id: string) => void;
  onGoTo?: (id: string) => void;
};

const LEFT_REASON = "They left.";
const NOWHERE_REASON = "Nowhere to go right now.";

function colorStyle(colorIndex: number): CSSProperties {
  return {
    "--sys-person-color": presenceColorVar(colorIndex),
  } as CSSProperties;
}

function isLinkRole(
  id: PersonCard["roleId"],
): id is (typeof REVIEW_ROLES)[number]["id"] {
  return REVIEW_ROLES.some((role) => role.id === id);
}

function stageIcon(stage: PersonCard["badge"]) {
  return STAGES.find((s) => s.id === stage)?.icon ?? "circle";
}

function PersonRows({
  card,
  onFollow,
  onGoTo,
  onSelect,
}: Handlers & { card: PersonCard; onSelect: () => void }) {
  return (
    <>
      <div
        className="avatar-card-head"
        aria-hidden="true"
        {...tip(cardTitle(card))}
      >
        <span className="avatar-card-who">
          <span className="avatar-card-name">{card.name}</span>
          {isLinkRole(card.roleId) ? (
            <RoleChip access={card.roleId} compact />
          ) : null}
        </span>
        <span className="avatar-card-meta">{cardWhere(card)}</span>
      </div>
      <MenuItem
        disabledReason={card.left ? LEFT_REASON : undefined}
        onSelect={() => {
          onFollow(card.id);
          onSelect();
        }}
      >
        <SystemIcon name={card.following ? "eye-off" : "eye"} size={16} />
        {card.following ? "Stop following" : "Follow"}
      </MenuItem>
      {card.goTo && onGoTo ? (
        <MenuItem
          disabledReason={
            card.left ? LEFT_REASON : card.nowhere ? NOWHERE_REASON : undefined
          }
          onSelect={() => {
            onGoTo(card.id);
            onSelect();
          }}
        >
          <SystemIcon name="arrow-right" size={16} />
          Go to where they are
        </MenuItem>
      ) : null}
    </>
  );
}

function PersonFace({
  card,
  handlers,
}: {
  card: PersonCard;
  handlers: Handlers;
}) {
  const [open, setOpen] = useState(false);
  const label = cardLabel(card);
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label={label}
      className="ui-menu-root sys-menu avatar-header-menu avatar-face-root"
      trigger={(t) => (
        <button
          type="button"
          className="avatar-face"
          {...t}
          aria-label={label}
          data-following={card.following || undefined}
          data-person={card.id}
          style={colorStyle(card.colorIndex)}
          {...tip(cardTitle(card))}
        >
          <PersonAvatar
            person={{ name: card.name, colorIndex: card.colorIndex }}
            size={24}
            drawn
          />
          {card.badge ? (
            <span className="avatar-face-badge" aria-hidden="true">
              <SystemIcon name={stageIcon(card.badge)} size={12} />
            </span>
          ) : null}
        </button>
      )}
    >
      <PersonRows {...handlers} card={card} onSelect={() => setOpen(false)} />
    </Menu>
  );
}

function MoreFaces({
  cards,
  handlers,
  className,
}: {
  cards: readonly PersonCard[];
  handlers: Handlers;
  className: string;
}) {
  const [open, setOpen] = useState(false);
  if (cards.length === 0) return null;
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label="More people"
      className={`ui-menu-root sys-menu avatar-header-menu ${className}`}
      trigger={(t) => (
        <button
          type="button"
          className="avatar-more"
          {...t}
          aria-label={overflowLabel(cards.length)}
          data-count={cards.length}
          {...tip({ text: overflowLabel(cards.length), drawnOnly: true })}
        />
      )}
    >
      {cards.map((card) => (
        <div
          key={card.id}
          className="avatar-card"
          role="group"
          aria-label={cardLabel(card)}
        >
          <PersonRows
            {...handlers}
            card={card}
            onSelect={() => setOpen(false)}
          />
        </div>
      ))}
    </Menu>
  );
}

function FollowingPill({
  card,
  onUnfollow,
}: {
  card: PersonCard;
  onUnfollow: () => void;
}) {
  return (
    <span className="avatar-follow" style={colorStyle(card.colorIndex)}>
      <Pill className="avatar-follow-pill">
        <SystemIcon name="locate-fixed" size={12} />
        <span className="avatar-follow-text" aria-hidden>
          Following {card.name}
        </span>
        <span className="sr-only">Following {card.srName}</span>
        <button
          type="button"
          className="sys-pill-x avatar-follow-x"
          aria-label={`Stop following ${card.srName}`}
          onClick={onUnfollow}
          {...tip("Stop following")}
        >
          <SystemIcon name="x" size={12} />
        </button>
      </Pill>
    </span>
  );
}

function FollowersBadge({
  self,
  person,
}: {
  self: SessionClient;
  person: PersonIdentity | undefined;
}) {
  return (
    <span
      className="avatar-stack-followers"
      role="img"
      aria-label={`${self.followers} following you`}
    >
      <span aria-hidden>
        <Avatar
          name={person?.name ?? self.client_id}
          colorIndex={self.meta?.color_index}
          sessionRole={self.role}
          ring="dashed"
          badge={self.followers}
        />
      </span>
    </span>
  );
}

type Props = {
  variant?: "menu" | "header" | "pill";
  others: readonly SessionClient[];
  self?: SessionClient;
  people: ReadonlyMap<string, PersonIdentity>;
  followingClientId: string | null;
  departed?: PersonIdentity;
  onFollow: (id: string) => void;
  onUnfollow?: () => void;
  onGoTo?: (id: string) => void;
  viewer?: PresenceViewer;
  held?: HeldRows;
};

export type HeldRows = {
  left: ReadonlySet<string>;
  goTo: ReadonlySet<string>;
};

export function AvatarStackView({
  variant = "header",
  others,
  self,
  people,
  followingClientId,
  departed,
  onFollow,
  onUnfollow,
  onGoTo,
  viewer,
  held,
}: Props) {
  const root = useRef<HTMLDivElement>(null);
  const closeMenu = useMenuClose();
  const cards = others.map((c) => {
    const card = personCard(c, people, viewer, followingClientId, departed);
    if (!held) return card;
    const goTo = held.goTo.has(card.id);
    const row = { ...card, goTo, nowhere: goTo && !card.goTo };
    return held.left.has(card.id) ? leftCard(row) : row;
  });

  if (variant === "menu") {
    if (cards.length === 0) {
      return null;
    }
    return (
      <MenuSection label="People">
        {cards.map((card) => (
          <div
            key={card.id}
            className="avatar-card"
            role="group"
            aria-label={cardLabel(card)}
          >
            <PersonRows
              onFollow={onFollow}
              onGoTo={onGoTo}
              card={card}
              onSelect={closeMenu}
            />
          </div>
        ))}
      </MenuSection>
    );
  }

  const handlers: Handlers = { onFollow, onGoTo };
  const followed = cards.find((card) => card.following);
  const unfollow = () => {
    if (!followed) return;
    const header = root.current;
    const menu = header
      ?.closest(".sys-app-header-host")
      ?.querySelector<HTMLElement>(".sys-header-project");
    (onUnfollow ?? (() => onFollow(followed.id)))();
    requestAnimationFrame(() => {
      if (!header) return;
      const faces = Array.from(
        header.querySelectorAll<HTMLButtonElement>(".avatar-face"),
      );
      const own = faces.find(
        (face) => face.dataset.person === followed.id && face.offsetParent,
      );
      const chip = Array.from(
        header.querySelectorAll<HTMLButtonElement>(".avatar-more"),
      ).find((trigger) => trigger.offsetParent);
      (own ?? chip ?? faces[0] ?? menu)?.focus();
    });
  };
  if (variant === "pill") {
    if (!followed) return null;
    return (
      <div className="avatar-header" ref={root}>
        <FollowingPill card={followed} onUnfollow={unfollow} />
      </div>
    );
  }

  if (cards.length === 0 && (self?.followers ?? 0) === 0) {
    return null;
  }
  return (
    <div className="avatar-header" ref={root}>
      {cards.length > 0 ? (
        <div className="avatar-faces" role="group" aria-label="People here">
          {cards.slice(0, 3).map((card) => (
            <PersonFace key={card.id} card={card} handlers={handlers} />
          ))}
          <MoreFaces
            cards={cards.slice(3)}
            handlers={handlers}
            className="avatar-more-root"
          />
          <MoreFaces
            cards={cards.slice(1)}
            handlers={handlers}
            className="avatar-phone-root"
          />
        </div>
      ) : null}
      {followed ? (
        <FollowingPill card={followed} onUnfollow={unfollow} />
      ) : null}
      {self && (self.followers ?? 0) > 0 ? (
        <FollowersBadge self={self} person={people.get(self.client_id)} />
      ) : null}
    </div>
  );
}
