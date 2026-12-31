import { useMemo } from "react";
import type { ActiveFault, EdgeState, ServiceState, ShopState, SystemInfo } from "../contract";
import { arrivingOf, clock, count, CUSTOMERS, describeService, faultLabel, labelOf, statusOf, type Tone } from "../format";
import { useMedia } from "../useMedia";
import { bands, path, tallLayout, USERS, wideLayout, type Box, type Layout } from "./layout";
import "./map.css";

const PLACES = 16;
/** Below this many retries a second the band is too thin to need words. */
const LABEL_RETRIES = 25;

export function StatusMark({ status }: { status: string }) {
  const { tone } = statusOf(status);
  return (
    <svg className={`mark mark--${tone}`} width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      {MARKS[tone]}
    </svg>
  );
}
const MARKS: Record<Tone, React.ReactNode> = {
  fine: <circle cx="8" cy="8" r="6.5" />,
  strained: <path d="M8 1 15.5 14.5H.5Z" />,
  // A full line: bars side by side, like the taken places below it.
  overloaded: <path d="M0 1h4v14H0zM6 1h4v14H6zM12 1h4v14h-4z" />,
  failing: <path d="M2.5 2.5l11 11M13.5 2.5l-11 11" />,
  unknown: <circle cx="8" cy="8" r="5.5" />,
};

/** The waiting line as places that fill up. The last place is only taken when the line is full. */
export function placesTaken(queue: number, limit: number): number {
  if (queue < 1 || limit <= 0) return 0;
  return queue >= limit * 0.98 ? PLACES : Math.min(PLACES - 1, Math.max(1, Math.round((queue / limit) * PLACES)));
}

function WaitingLine({ state }: { state: ServiceState }) {
  const taken = placesTaken(state.queue, state.queue_limit);
  return (
    <span className={`line${taken === PLACES ? " line--full" : ""}`}>
      <span className="line__places" aria-hidden="true">
        {Array.from({ length: PLACES }, (_, i) => (
          <i key={i} className={i < taken ? "is-taken" : undefined} />
        ))}
      </span>
      <span className="line__count">
        {count(state.queue)}
        <span className="sr-only"> waiting{taken === PLACES && ", the line is full"}</span>
      </span>
    </span>
  );
}

function FaultTag({ box, faults, system }: { box: Box; faults: ActiveFault[]; system: SystemInfo }) {
  const [first] = faults;
  if (!first) return null;
  const text =
    faults.length === 1 ? faultLabel(system.faults, first) : `${faults.length} problems`;
  return (
    <foreignObject x={box.x} y={box.y - 14} width={200} height={24} className="tag-holder">
      <span className="tag">
        <span className="tag__text">{text}</span> {clock(Math.max(...faults.map((fault) => fault.ends_in_s)))}
      </span>
    </foreignObject>
  );
}

interface LineProps {
  layout: Layout;
  edge: EdgeState;
  port: number;
  dim: boolean;
}

function Line({ layout, edge, port, dim }: LineProps) {
  const from = layout.boxes[edge.source];
  const to = layout.boxes[edge.target];
  if (!from || !to) return null;
  const { first, retry } = bands(layout.kind, edge.attempts_rps, edge.retry_rps);
  const firstPath = path(layout, from, to, port, -retry / 2);
  const retryPath = path(layout, from, to, port, first / 2);
  return (
    <g className={dim ? "is-dim" : undefined}>
      <path className="flow__bed" d={path(layout, from, to, port, 0)} />
      {first > 0 && <path className="flow flow--first" d={firstPath} strokeWidth={first} />}
      {first > 0 && <path className="flow__beat" d={firstPath} strokeWidth={first} />}
      {retry > 0 && <path className="flow flow--retry" d={retryPath} strokeWidth={retry} />}
    </g>
  );
}

/** Under a service: how many retries it sends, over all its lines. */
function RetryLabel({ box, kind, retriesRps }: { box: Box; kind: Layout["kind"]; retriesRps: number }) {
  if (retriesRps < LABEL_RETRIES) return null;
  const end = kind === "tall";
  return (
    <text
      className="flow__label"
      x={end ? box.x + box.width : box.x}
      y={box.y + box.height + 21}
      textAnchor={end ? "end" : "start"}
    >
      {count(retriesRps)} repeats/s
    </text>
  );
}

interface Props {
  system: SystemInfo;
  state: ShopState | null;
  /** Live and running, so the lines move. */
  moving: boolean;
  focused: readonly string[];
  onFocus(names: string[]): void;
}

export function SystemMap({ system, state, moving, focused, onFocus }: Props) {
  const wide = useMedia("(min-width: 1000px)");
  const layout = useMemo(
    () => (wide ? wideLayout : tallLayout)(system.services, system.edges),
    [system.services, system.edges, wide],
  );
  const byName = new Map(state?.services.map((service) => [service.name, service]));
  const faultsAt = (name: string) =>
    state?.active_faults.filter(({ target }) => target === name || target.split("->")[1] === name) ?? [];

  /** Lines that leave the same service start apart from each other. */
  const portOf = ({ source, target }: { source: string; target: string }) => {
    const siblings = system.edges.filter((edge) => edge.source === source);
    return (siblings.findIndex((edge) => edge.target === target) - (siblings.length - 1) / 2) * 28;
  };
  const edges = state?.edges ?? [];
  const isDim = (...names: string[]) => focused.length > 0 && !names.some((name) => focused.includes(name));
  const arriving = state && arrivingOf(state);
  const shown = system.services.filter((service) => focused.includes(service.name));

  return (
    <section className={`map map--${layout.kind}${moving ? " is-moving" : ""}`} aria-label="Live map of the shop">
      <svg className="map__svg" viewBox={`0 0 ${layout.width} ${layout.height}`} role="group" aria-label="Services">
        <g aria-hidden="true">
          {edges.map((edge) => (
            <Line
              key={`${edge.source}->${edge.target}`}
              layout={layout}
              edge={edge}
              port={portOf(edge)}
              dim={isDim(edge.source, edge.target)}
            />
          ))}
        </g>
        <Holder box={layout.boxes[USERS]!}>
          <div className={`node node--users${isDim(USERS) ? " is-dim" : ""}`}>
            <span className="node__name">{CUSTOMERS}</span>
            <span className="node__plain">{arriving !== null ? `${count(arriving)} orders a second` : "People placing orders"}</span>
          </div>
        </Holder>
        {system.services.map((info) => {
          const { name } = info;
          const service = byName.get(name);
          const status = statusOf(service?.status ?? "");
          const picked = focused.includes(name);
          return (
            <Holder key={name} box={layout.boxes[name]!}>
              <button
                type="button"
                className={`node node--${status.tone}${isDim(name) ? " is-dim" : ""}${picked ? " is-picked" : ""}`}
                aria-pressed={picked}
                onClick={() => onFocus(picked && focused.length === 1 ? [] : [name])}
              >
                <span className="node__name">{info.label}</span>
                {service && (
                  <>
                    <span className={`node__status text--${status.tone}`}>
                      <StatusMark status={service.status} />
                      {status.word}
                    </span>
                    {service.queue >= 1 && <WaitingLine state={service} />}
                  </>
                )}
              </button>
            </Holder>
          );
        })}
        <g aria-hidden="true">
          {system.services.map(({ name }) => (
            <RetryLabel
              key={name}
              box={layout.boxes[name]!}
              kind={layout.kind}
              retriesRps={edges.reduce((sum, edge) => sum + (edge.source === name ? edge.retry_rps : 0), 0)}
            />
          ))}
        </g>
        {[USERS, ...system.services.map((service) => service.name)].map((name) => (
          <FaultTag key={name} box={layout.boxes[name]!} faults={faultsAt(name)} system={system} />
        ))}
      </svg>
      <ul className="sr-only" aria-label="Traffic between services">
        {edges.map((edge) => (
          <li key={`${edge.source}->${edge.target}`}>
            {labelOf(system, edge.source)} to {labelOf(system, edge.target)}: {count(edge.attempts_rps)} requests a
            second, {count(edge.retry_rps)} of them repeats.
          </li>
        ))}
      </ul>
      {shown.length > 0 ? (
        <p className="map__note">
          <span>
            {shown.length === 1
              ? describeService(shown[0]!, byName.get(shown[0]!.name))
              : `Showing ${shown.map((service) => service.label).join(", ")}.`}
          </span>
          <button type="button" className="link" onClick={() => onFocus([])}>
            Show all
          </button>
        </p>
      ) : (
        <ul className="map__note legend" aria-label="How to read the map">
          <li>Pick a part to see its numbers.</li>
          {edges.some((edge) => edge.retry_rps > 0) && (
            <li>
              <i className="swatch swatch--retry" /> Repeats: the same request, sent again
            </li>
          )}
          {state?.services.some((service) => service.queue >= 1) && (
            <li>
              <span className="line__places swatch--line">
                {Array.from({ length: 6 }, (_, i) => (
                  <i key={i} className={i < 4 ? "is-taken" : undefined} />
                ))}
              </span>{" "}
              Requests waiting in line
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

function Holder({ box, children }: { box: Box; children: React.ReactNode }) {
  return (
    <foreignObject x={box.x} y={box.y} width={box.width} height={box.height} className="holder">
      {children}
    </foreignObject>
  );
}
