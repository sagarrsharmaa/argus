import { inTrouble } from "../case/live";
import type { ServiceState, ShopState, SystemInfo } from "../contract";
import { arrivingOf, count, CUSTOMERS, labelOf, ordersOfTen, statusOf } from "../format";
import { useMedia } from "../useMedia";
import { Marks, placesOf } from "./Marks";
import { Parcel } from "./Parcel";
import "./picture.css";

/** The service whose line fills up in this shop. */
const MAIN = "orders";
/** Below this many repeats a second there is no loop to draw. */
const LEAST_REPEATS = 25;

interface TextProps {
  x: number;
  y: number;
  size?: number;
  anchor?: "start" | "middle" | "end";
  kind?: "strong" | "quiet" | "loop";
  children: React.ReactNode;
}
const Text = ({ x, y, size = 18, anchor = "start", kind = "strong", children }: TextProps) => (
  <text x={x} y={y} fontSize={size} textAnchor={anchor} className={`word word--${kind}`}>
    {children}
  </text>
);

const lineText = ({ queue, queue_limit }: ServiceState) =>
  queue < 1 ? "Nobody is waiting" : `${count(queue)} waiting.${queue >= queue_limit * 0.98 ? " The line is full." : ""}`;

interface Props {
  state: ShopState;
  system: SystemInfo;
  /** Who asks whom again, if the picture is about that. */
  loop?: { from: string; to: string } | null;
}

/**
 * The whole story in one picture: who asks, the waiting line, who works on it, and what gets through.
 * Everything in it is the live state. The line stays full because failed tries join it again, so the
 * arrow moves and the line does not.
 */
export function ShopPicture({ state, system, loop }: Props) {
  const wide = useMedia("(min-width: 48.01rem)");
  const place = state.services.find(({ name }) => name === (loop?.to ?? MAIN)) ?? state.services[0];
  if (!place) return null;
  const edge = loop && state.edges.find(({ source, target }) => source === loop.from && target === loop.to);
  const repeats = edge && edge.retry_rps >= LEAST_REPEATS ? edge : null;

  const orders = ordersOfTen(state.users);
  const through = orders?.through ?? 0;
  const slowly = through === 10 && inTrouble(state) ? ", slowly" : "";
  const result = orders ? `${orders.share} orders get through${slowly}` : "No orders right now";
  const well = through === 10 && !slowly;
  const status = statusOf(place.status);
  const at = labelOf(system, place.name);
  const from = loop ? labelOf(system, loop.from) : CUSTOMERS;
  const rate = arrivingOf(state);
  const arriving = rate === null ? "" : `${count(rate)} orders a second`;
  const asks = repeats && `asks ${count(repeats.attempts_rps)} times`;
  const line = lineText(place);
  const label = [
    `${from}: ${[arriving, asks].filter(Boolean).join(", ")}.`,
    `The waiting line at ${at}: ${line.replace(/\.?$/, ".")}`,
    `${at}: ${status.word}.`,
    `${result}.`,
    ...(repeats ? [`When a try fails, ${from} asks again and joins the line again.`] : []),
  ].join(" ");
  const { taken, places, unit } = placesOf(place);
  // A short line stands next to the service, and so do its words.
  const short = places <= 4;
  const pipe = `pipe${well ? "" : " pipe--sick"}`;
  const box = `box box--${status.tone}`;

  if (!wide) {
    const top = repeats ? 78 : 44;
    const bottom = top + 124;
    return (
      <figure className="picture">
        <svg viewBox={`0 0 358 ${bottom + 104}`} role="img" aria-label={label}>
          <text x={0} y={18} fontSize={18} className="word">
            {from}
            <tspan className="word--quiet" fontSize={16} dx={10}>
              {/* Both do not fit with their unit. */}
              {asks ? [arriving.replace(/ a second$/, ""), asks].filter(Boolean).join(", ") : arriving}
            </tspan>
          </text>
          {repeats ? (
            <>
              <Text x={0} y={56} size={16.5} kind="loop">
                It fails, so {from} asks again
              </Text>
              <LoopArrow
                d={`M126 ${bottom + 66}H336Q350 ${bottom + 66} 350 ${bottom + 52}V64Q350 50 336 50H292`}
                head="M294 36v28l-20-14z"
              />
            </>
          ) : (
            <path className={pipe} d={short ? `M294 14V${top - 2}` : `M155 28V${top - 4}`} />
          )}
          <Marks x={0} y={top} pitch={31} taken={taken} places={places} />
          <Text x={0} y={bottom + 20} size={16.5}>
            {line}
          </Text>
          <rect className={box} x={1.5} y={bottom + 34} width={122} height={62} rx={8} />
          <Text x={62} y={bottom + 61} size={18} anchor="middle">
            {at}
          </Text>
          <Text x={62} y={bottom + 82} size={16} anchor="middle" kind="quiet">
            {status.word}
          </Text>
          {!repeats && (
            <>
              <path className={pipe} d={`M124 ${bottom + 65}H158`} />
              {Array.from({ length: 10 }, (_, i) => (
                <Parcel
                  key={i}
                  x={170 + (i % 5) * 39}
                  y={bottom + 37 + Math.floor(i / 5) * 31}
                  size={0.82}
                  through={i < through}
                />
              ))}
            </>
          )}
        </svg>
        <figcaption>
          <b>{result}</b>
          <Scale unit={unit} shown={taken > 0} />
        </figcaption>
      </figure>
    );
  }

  const top = repeats ? 96 : 12;
  return (
    <figure className="picture">
      <svg viewBox={`0 0 1152 ${top + 218}`} role="img" aria-label={label}>
        <Text x={0} y={top + (asks ? 66 : 82)} size={20}>
          {from}
        </Text>
        <Text x={0} y={top + (asks ? 93 : 109)} size={17} kind="quiet">
          {arriving}
        </Text>
        {asks && (
          <Text x={0} y={top + 120} size={17} kind="quiet">
            {asks}
          </Text>
        )}
        <path className={pipe} d={`M196 ${top + 88}H${short ? 648 : 252}`} />
        {well && <path className="crawl" d={`M196 ${top + 88}H${short ? 648 : 252}`} />}
        <Marks x={262} y={top} pitch={44} taken={taken} places={places} />
        <Text x={short ? 702 : 482} y={top + 206} anchor={short ? "end" : "middle"}>
          {line}
        </Text>
        <path className={pipe} d={`M712 ${top + 88}H744`} />
        <rect className={box} x={744} y={top + 34} width={128} height={108} rx={10} />
        <Text x={808} y={top + 84} size={20} anchor="middle">
          {at}
        </Text>
        <Text x={808} y={top + 110} size={16} anchor="middle" kind="quiet">
          {status.word}
        </Text>
        <path className={pipe} d={`M872 ${top + 88}H912`} />
        {well && <path className="crawl" d={`M872 ${top + 88}H912`} />}
        {Array.from({ length: 10 }, (_, i) => (
          <Parcel key={i} x={924 + (i % 5) * 47} y={top + 46 + Math.floor(i / 5) * 48} through={i < through} />
        ))}
        <Text x={1152} y={top + 206} anchor="end">
          {result}
        </Text>
        {repeats && (
          <>
            <LoopArrow
              d={`M808 ${top + 26}V68Q808 40 780 40H252Q224 40 224 68V${top + 58}`}
              head={`M210 ${top + 54}h28l-14 22z`}
            />
            <Text x={516} y={22} size={19} anchor="middle" kind="loop">
              It fails, so {from} asks again
            </Text>
          </>
        )}
      </svg>
      <figcaption>
        <Scale unit={unit} shown={taken > 0} />
      </figcaption>
    </figure>
  );
}

const LoopArrow = ({ d, head }: { d: string; head: string }) => (
  <>
    <path className="loop-arrow" d={d} />
    <path className="crawl" d={d} />
    <path className="loop-arrow__head" d={head} />
  </>
);

/** What one mark stands for. Not needed while there are none. */
const Scale = ({ unit, shown }: { unit: number; shown: boolean }) =>
  shown && (
    <span className="small scale" aria-hidden="true">
      <i /> = {count(unit)} waiting
    </span>
  );
