import { useEffect, useMemo, useState } from "react";
import { useArgus } from "../../data/store";
import { Icon, Laptop, type IconName } from "../icons";
import { useNarrow, useStill } from "../media";
import { findingsOf, placeNumber, type Computer } from "../model";
import type { Story } from "../useStory";

interface Spot {
  x: number;
  y: number;
}

/** The reveal: 0 everyone in place, 1 the group lights up, 2 it gathers, 3 the links and reasons show. */
const REVEAL_MS = [500, 1500, 2700];
const LAST_PHASE = REVEAL_MS.length;

function gridSpot(i: number, total: number, narrow: boolean): Spot {
  const columns = narrow ? 5 : 11;
  const rows = Math.ceil(total / columns);
  const row = Math.floor(i / columns);
  // A last row that is not full stands in the middle.
  const inRow = Math.min(columns, total - row * columns);
  const x = 50 + ((i % columns) - (inRow - 1) / 2) * (100 / columns);
  return { x, y: ((row + 0.5) / rows) * 100 };
}

/** The group stands in a ring around the place they share. */
function groupSpot(i: number, total: number, narrow: boolean): Spot {
  const start = total % 2 === 0 ? -90 - 180 / total : 90;
  const angle = ((start + (360 / total) * i) * Math.PI) / 180;
  const centre = narrow ? { x: 50, y: 58, rx: 32, ry: 28 } : { x: 29, y: 57, rx: 20, ry: 27 };
  return { x: centre.x + centre.rx * Math.cos(angle), y: centre.y + centre.ry * Math.sin(angle) };
}
const hubSpot = (narrow: boolean): Spot => (narrow ? { x: 50, y: 57 } : { x: 29, y: 55 });

function crowdSpot(i: number, total: number, narrow: boolean): Spot {
  const columns = Math.ceil(total / 2);
  const span = narrow ? 100 : 57;
  return { x: (((i % columns) + 0.5) / columns) * span, y: Math.floor(i / columns) * (narrow ? 5 : 7) + 4 };
}

function Places({ story }: { story: Story }) {
  const { incidents, incident } = useArgus();
  const { t } = story;
  return (
    <div className="s-places" role="group" aria-label={t.look.place}>
      {incidents.map((item) => {
        const real = item.source === "ctu13";
        const n = placeNumber(incidents, item.id);
        return (
          <button
            type="button"
            key={item.id}
            className="s-place"
            aria-pressed={item.id === incident?.id}
            onClick={() => story.choosePlace(item.id)}
          >
            <Icon name={real ? "university" : "office"} />
            <span>
              <b>{real ? t.look.university(n) : t.look.office(n)}</b>
              <small>{real ? t.look.real : t.look.madeUp}</small>
            </span>
          </button>
        );
      })}
    </div>
  );
}

function Finding({ icon, title, children }: { icon: IconName; title: string; children: string }) {
  return (
    <li>
      <span className="s-found__icon">
        <Icon name={icon} />
      </span>
      <div>
        <b>{title}</b>
        <p>{children}</p>
      </div>
    </li>
  );
}

function Found({ story, shown }: { story: Story; shown: boolean }) {
  const { incident } = useArgus();
  const findings = useMemo(() => (incident ? findingsOf(incident) : null), [incident]);
  const { compare } = story.t;
  const { group, guesses } = story;
  if (!findings) return null;
  const { seconds, rare, flood, sameSize, hasPlace } = findings;
  const hits = group.filter((item) => guesses.has(item.id)).length;
  const alone = group.filter((item) => item.alone === "picked").length;
  return (
    <div className="s-card s-found" data-shown={shown}>
      <h2>{compare.found}</h2>
      <ul>
        {seconds !== null && (
          <Finding icon="clock" title={compare.moment}>
            {compare.momentBody(seconds)}
          </Finding>
        )}
        {hasPlace && (
          <Finding icon="place" title={compare.place}>
            {rare ? compare.placeBody(rare.used, rare.of) : compare.placeBodyPlain}
          </Finding>
        )}
        {flood && (
          <Finding icon="flood" title={compare.flood}>
            {compare.floodBody(flood.computers, group.length, flood.rate)}
          </Finding>
        )}
        {!flood && sameSize && (
          <Finding icon="size" title={compare.size}>
            {compare.sizeBody}
          </Finding>
        )}
      </ul>
      <div className="s-found__alone">
        {guesses.size > 0 && <p>{compare.guess(hits, group.length)}</p>}
        <p>{compare.alone(alone, group.length)}</p>
      </div>
    </div>
  );
}

const at = ({ x, y }: Spot) => ({ left: `${x}%`, top: `${y}%` });

/**
 * Two steps on one board: first every computer in a grid, then the group. The computers stay the
 * same elements, so the visitor sees the very ones they looked at move together.
 */
export function Network({ story }: { story: Story }) {
  const { t, computers, group, guesses, toggleGuess, nameOf } = story;
  const narrow = useNarrow();
  const still = useStill();
  const together = story.step === "compare";
  const [phase, setPhase] = useState(0);
  const [round, setRound] = useState(0);

  useEffect(() => {
    if (!together) {
      setPhase(0);
      return;
    }
    if (still) {
      setPhase(LAST_PHASE);
      return;
    }
    setPhase(0);
    const timers = REVEAL_MS.map((ms, i) => setTimeout(() => setPhase(i + 1), ms));
    return () => timers.forEach(clearTimeout);
  }, [together, still, round]);

  const active = computers.find((item) => item.node.baseline)?.node.baseline?.of ?? 0;
  const gathered = phase >= 2;
  const crowd = computers.length - group.length;
  const hub = hubSpot(narrow);
  let groupIndex = 0;
  let crowdIndex = 0;
  const placed = computers.map((item, i) => {
    const own = item.inGroup
      ? groupSpot(groupIndex++, group.length, narrow)
      : crowdSpot(crowdIndex++, crowd, narrow);
    return { item, spot: gathered ? own : gridSpot(i, computers.length, narrow) };
  });

  const label = (item: Computer) =>
    `${nameOf(item.id)}, ${t.look.bars(item.bars)}${guesses.has(item.id) ? `, ${t.look.suspected}` : ""}`;

  return (
    <div className="s-network" data-phase={phase} data-step={story.step}>
      {!together && <Places story={story} />}
      <div className="s-board" role="group" aria-label={together ? t.compare.group : t.look.board}>
        {together && (
          <>
            <div className="s-ring" aria-hidden="true" />
            <svg className="s-links" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
              {placed
                .filter(({ item }) => item.inGroup)
                .map(({ item, spot }) => (
                  <path key={item.id} pathLength={1} d={`M${spot.x} ${spot.y} ${hub.x} ${hub.y}`} />
                ))}
            </svg>
            <span className="s-hub" style={at(hub)} aria-hidden="true">
              <Icon name="place" />
            </span>
            <ul className="s-hidden">
              {group.map((item) => (
                <li key={item.id}>
                  {nameOf(item.id)}. {t.compare.status[item.alone]}
                </li>
              ))}
            </ul>
          </>
        )}
        {placed.map(({ item, spot }) => (
          <button
            type="button"
            key={item.id}
            className="s-computer"
            style={at(spot)}
            data-group={together && item.inGroup}
            aria-label={label(item)}
            aria-pressed={guesses.has(item.id)}
            aria-hidden={together}
            disabled={together}
            onClick={() => toggleGuess(item.id)}
          >
            <Laptop bars={item.bars} />
            <span className="s-computer__name">
              {narrow && !(together && item.inGroup) ? item.number : nameOf(item.id)}
            </span>
            {together && item.inGroup && (
              <span className={`s-alone s-alone--${item.alone}`}>{t.compare.status[item.alone]}</span>
            )}
            {guesses.has(item.id) && (
              <span className="s-computer__flag">
                <Icon name="question" />
              </span>
            )}
          </button>
        ))}
        {together && phase === LAST_PHASE && !still && (
          <button
            type="button"
            className="s-quiet s-replay"
            aria-label={t.compare.again}
            title={t.compare.again}
            onClick={() => setRound((n) => n + 1)}
          >
            <Icon name="replay" />
          </button>
        )}
      </div>
      {together && <Found story={story} shown={phase === LAST_PHASE} />}
      {!together && (
        <p className="s-note" role="status">
          {t.look.picked(guesses.size)} {active > 0 && t.look.shown(computers.length, active)}
        </p>
      )}
    </div>
  );
}
