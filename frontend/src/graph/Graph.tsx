import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useLit } from "../data/lit";
import { useRoving } from "../data/roving";
import { useArgus, type View } from "../data/store";
import { bytes, count, plural, shortIp } from "../format";
import type { Incident, Link, Node } from "../types";
import { layoutGraph, markScale, sharedServers, type Placed } from "./layout";
import "./graph.css";

/** The grid's own radius comes from the layout. */
const RADIUS: Record<Placed["tier"], number> = { grid: 15, group: 17, shared: 10, context: 5, hidden: 4 };
const MOVE_MS = 700; // --move in tokens.css

type Hover = { kind: "node"; node: Node } | { kind: "link"; link: Link } | null;

function useSize() {
  const ref = useRef<HTMLDivElement>(null);
  // Nothing is drawn before the first measurement, or the marks would fly in from a guessed size.
  const [size, setSize] = useState(
    typeof ResizeObserver === "undefined" ? { width: 720, height: 420 } : { width: 0, height: 0 },
  );
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry) return;
      const { width, height } = entry.contentRect;
      if (width > 0 && height > 0) setSize({ width, height });
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return { ref, ...size };
}

const onKeyActivate = (action: () => void) => (event: KeyboardEvent) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  event.preventDefault();
  action();
};

/** Colour is the risk score itself: grey at zero, then one orange ramp up to 100. */
const riskFill = (risk: number) =>
  risk > 0 ? `color-mix(in oklab, var(--risk-low), var(--risk-high) ${Math.min(risk, 100)}%)` : "var(--node-quiet)";

function nodeName(node: Node, view: View): string {
  if (node.role === "server") return `Server ${node.id}`;
  if (view === "group") return `Device ${node.id}, risk ${Math.round(node.risk)} out of 100`;
  const { baseline } = node;
  if (!baseline) return `Device ${node.id}, not scored on its own`;
  return `Device ${node.id}, rank ${baseline.rank} of ${baseline.of}, ${baseline.flagged ? "flagged" : "not flagged"} on its own`;
}

function Caption({ incident, view }: { incident: Incident; view: View }) {
  if (view === "group") {
    return (
      <p className="graph__caption">
        <strong>Compared with each other, {plural(incident.group.device_ids.length, "device")} move together.</strong>{" "}
        {incident.group.reasons[0]}
      </p>
    );
  }
  const devices = incident.nodes.filter((node) => node.role === "device");
  const members = devices.filter((node) => node.in_group);
  const flagged = (nodes: Node[]) => nodes.filter((node) => node.baseline?.flagged).length;
  return (
    <p className="graph__caption">
      <strong>
        Judged one at a time, {flagged(members)} of the {members.length} grouped devices {flagged(members) === 1 ? "is" : "are"}{" "}
        flagged.
      </strong>{" "}
      Isolation Forest flags {flagged(devices)} of the {devices.length} devices shown. Numbers are its rank, 1 being the most unusual.
    </p>
  );
}

function Legend({ view }: { view: View }) {
  return view === "device" ? (
    <ul className="legend">
      <li>
        <i className="key key--flagged" /> Flagged on its own
      </li>
      <li>
        <i className="key key--quiet" /> Not flagged
      </li>
    </ul>
  ) : (
    <ul className="legend">
      <li>
        <i className="key key--ramp" /> Risk score, 0 to 100
      </li>
      <li>
        <i className="key key--server" /> Server
      </li>
      <li>
        <i className="key key--link" /> Similar behaviour, thicker is closer
      </li>
    </ul>
  );
}

function Tip({ hover, width, height, at }: { hover: NonNullable<Hover>; width: number; height: number; at: Placed }) {
  const style = {
    [at.x > width / 2 ? "right" : "left"]: at.x > width / 2 ? width - at.x + 24 : at.x + 24,
    [at.y > height / 2 ? "bottom" : "top"]: at.y > height / 2 ? height - at.y : at.y,
  };
  let body: ReactNode;
  if (hover.kind === "link") {
    const { link } = hover;
    body = (
      <>
        <b className="mono">
          {shortIp(link.a)} and {shortIp(link.b)}
        </b>
        <p>Similarity {link.score.toFixed(2)} out of 1</p>
        <table>
          <thead>
            <tr>
              <th>Shared</th>
              <th>Rare</th>
              <th>Timing</th>
              <th>Size</th>
              <th>Volume</th>
            </tr>
          </thead>
          <tbody>
            {link.evidence.slice(0, 4).map((item, i) => (
              <tr key={i}>
                <td className="mono">{item.dst ? `${item.dst} ${item.service}` : item.service}</td>
                <td>{item.rarity.toFixed(2)}</td>
                <td>{item.timing.toFixed(2)}</td>
                <td>{item.size.toFixed(2)}</td>
                <td>{item.volume.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </>
    );
  } else {
    const { node } = hover;
    body = (
      <>
        <b className="mono">{node.id}</b>
        <p>
          {node.role === "server" ? "Server" : "Device"}, {plural(node.flows, "flow")}
          {node.role === "device" && `, ${plural(node.destinations, "destination")}, ${bytes(node.bytes_out)} sent`}
        </p>
        {node.baseline && (
          <p>
            On its own: rank {count(node.baseline.rank)} of {count(node.baseline.of)},{" "}
            {node.baseline.flagged ? "flagged" : "not flagged"}
          </p>
        )}
        {node.role === "device" && <p>Compared with others: risk {Math.round(node.risk)} out of 100</p>}
        {node.reasons.slice(0, 3).map((reason) => (
          <p key={reason}>{reason}</p>
        ))}
      </>
    );
  }
  return (
    <div className="tip" style={style} role="tooltip">
      {body}
    </div>
  );
}

function GraphCanvas({ incident }: { incident: Incident }) {
  const { view, highlight, setHighlight } = useArgus();
  const lit = useLit();
  const { ref, width, height } = useSize();
  const [hover, setHover] = useState<Hover>(null);
  const { places, centre, groupRadius, gridMark } = useMemo(
    () => layoutGraph(incident, view, width, height),
    [incident, view, width, height],
  );
  // Marks glide when the view changes. When only the panel changes size, such as while the page loads,
  // they jump: gliding would draw them across each other for most of a second.
  const size = `${width}x${height}`;
  const drawn = useRef({ view, size, movedAt: -MOVE_MS });
  const still =
    drawn.current.view === view &&
    drawn.current.size !== size &&
    performance.now() - drawn.current.movedAt > MOVE_MS;
  useEffect(() => {
    const { view: before, movedAt } = drawn.current;
    drawn.current = { view, size, movedAt: before === view ? movedAt : performance.now() };
  }, [view, size]);
  const grouped = view === "group";
  const linkKey = (link: Link) => `${link.a}-${link.b}`;
  const reachable = (node: Node) => !["context", "hidden"].includes(places.get(node.id)?.tier ?? "hidden");
  const { group, item } = useRoving([
    ...(grouped ? incident.links.map(linkKey) : []),
    ...incident.nodes.filter(reachable).map((node) => node.id),
  ]);
  const scale = markScale(width, height);
  const contacts = useMemo(() => {
    const pairs = new Map<string, { src: string; dst: string }>();
    for (const { src, dst } of incident.events) pairs.set(`${src}>${dst}`, { src, dst });
    return [...pairs.values()];
  }, [incident]);
  /** Unnamed servers first, so their marks stay under the labels. The same in both views, so moves animate. */
  const drawOrder = useMemo(() => {
    const named = new Set(sharedServers(incident));
    const under = (node: Node) => node.role === "server" && !named.has(node.id);
    return [...incident.nodes.filter(under), ...incident.nodes.filter((node) => !under(node))];
  }, [incident]);
  const members = useMemo(() => new Set(incident.group.device_ids), [incident]);

  useEffect(() => setHover(null), [view, incident]);

  const toggle = (ids: string[]) =>
    setHighlight(ids.length === highlight.size && ids.every((id) => highlight.has(id)) ? [] : ids);
  const at = (id: string) => places.get(id);
  const hoveredId = hover?.kind === "node" ? hover.node.id : null;
  const anyLit = incident.nodes.some((node) => lit.has(node.id));

  const tipAt = (): Placed | undefined => {
    if (!hover) return undefined;
    if (hover.kind === "node") return at(hover.node.id);
    const a = at(hover.link.a);
    const b = at(hover.link.b);
    return a && b ? { ...a, x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } : undefined;
  };
  const tip = tipAt();

  return (
    <div className="graph__stage" ref={ref} data-view={view} data-still={still}>
      <svg
        width={width}
        height={height}
        role="group"
        aria-label={`${grouped ? "Devices linked by similar behaviour" : "Devices ranked one at a time"}. Arrow keys move between them.`}
        {...group}
        onClick={(event) => event.target === event.currentTarget && setHighlight([])}
      >
        <g className="graph__relations" aria-hidden={!grouped}>
          <circle className="halo" cx={centre.x} cy={centre.y} r={groupRadius + 34 * scale} />
          {grouped &&
            contacts.map(({ src, dst }) => {
              const a = at(src);
              const b = at(dst);
              const shown = src === hoveredId || dst === hoveredId || (members.has(src) && b?.tier === "shared");
              if (!a || !b || !shown) return null;
              const strong = lit.has(src) && lit.has(dst);
              return (
                <line
                  key={`${src}>${dst}`}
                  className={strong ? "contact contact--lit" : "contact"}
                  x1={a.x}
                  y1={a.y}
                  x2={b.x}
                  y2={b.y}
                />
              );
            })}
          {grouped &&
            incident.links.map((link) => {
              const a = at(link.a);
              const b = at(link.b);
              if (!a || !b) return null;
              const line = { x1: a.x, y1: a.y, x2: b.x, y2: b.y };
              const ids = [link.a, link.b, ...link.evidence.flatMap((item) => item.event_ids)];
              return (
                <g
                  key={linkKey(link)}
                  className="link"
                  role="button"
                  {...item(linkKey(link))}
                  aria-label={`${link.a} and ${link.b}, similarity ${link.score.toFixed(2)} out of 1`}
                  onPointerEnter={() => setHover({ kind: "link", link })}
                  onPointerLeave={() => setHover(null)}
                  onFocus={() => setHover({ kind: "link", link })}
                  onBlur={() => setHover(null)}
                  onClick={() => toggle(ids)}
                  onKeyDown={onKeyActivate(() => toggle(ids))}
                >
                  <line className="link__hit" {...line} />
                  <line className="link__line" strokeWidth={1.5 + link.score * 4} {...line} />
                </g>
              );
            })}
        </g>

        {(width > 0 ? drawOrder : []).map((node) => {
          const place = at(node.id);
          if (!place) return null;
          const hidden = place.tier === "hidden";
          const mark = place.tier === "grid" ? gridMark : null;
          const r = mark?.radius ?? RADIUS[place.tier] * scale;
          const flagged = node.baseline?.flagged ?? false;
          const labelled = place.tier !== "context" && !hidden;
          // Group labels point outward, or above and below on a narrow canvas. Servers beside the group
          // are labelled above, clear of the group labels.
          const stacked = Math.sin(place.angle) < (place.tier === "shared" ? 0.5 : -0.3) ? -Math.PI / 2 : Math.PI / 2;
          const outward = place.tier === "group" && width >= 560 ? place.angle : stacked;
          const cos = Math.cos(outward);
          const anchor = Math.abs(cos) < 0.35 ? "middle" : cos > 0 ? "start" : "end";
          const show = () => setHover({ kind: "node", node });
          return (
            <g
              key={node.id}
              className="node"
              data-tier={place.tier}
              data-role={node.role}
              data-flagged={!grouped && flagged}
              data-lit={lit.has(node.id)}
              data-dim={anyLit && !lit.has(node.id)}
              style={{ transform: `translate(${place.x}px, ${place.y}px)` }}
              role="button"
              {...(reachable(node) ? item(node.id) : { tabIndex: -1 })}
              aria-hidden={hidden}
              aria-label={nodeName(node, view)}
              aria-pressed={highlight.has(node.id)}
              onPointerEnter={show}
              onPointerLeave={() => setHover(null)}
              onFocus={show}
              onBlur={() => setHover(null)}
              onClick={() => toggle([node.id])}
              onKeyDown={onKeyActivate(() => toggle([node.id]))}
            >
              <circle className="node__hit" r={Math.max(r + 4, 12)} />
              {node.role === "server" ? (
                <rect className="node__mark" x={-r} y={-r} width={r * 2} height={r * 2} rx={2} />
              ) : (
                <circle className="node__mark" r={r} style={grouped ? { fill: riskFill(node.risk) } : undefined} />
              )}
              {!grouped && node.baseline && (
                <text
                  className="node__rank"
                  textAnchor="middle"
                  dy="0.36em"
                  style={mark ? { fontSize: mark.radius } : undefined}
                >
                  {node.baseline.rank}
                </text>
              )}
              {labelled && (
                <text
                  className="node__label"
                  x={cos * (r + 7)}
                  y={mark?.labelY ?? Math.sin(outward) * (r + 13)}
                  dy="0.32em"
                  style={mark ? { fontSize: mark.fontSize } : undefined}
                  textAnchor={anchor}
                >
                  {node.role === "server" ? node.id : shortIp(node.id)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      {hover && tip && <Tip hover={hover} width={width} height={height} at={tip} />}
    </div>
  );
}

const VIEWS: { id: View; label: string }[] = [
  { id: "device", label: "One at a time" },
  { id: "group", label: "As a group" },
];

export function GraphPanel() {
  const { incident, view, setView } = useArgus();
  return (
    <section className="panel graph" aria-label="Network graph">
      <div className="panel__head">
        <div className="toggle" role="group" aria-label="How to look at the devices">
          {VIEWS.map(({ id, label }) => (
            <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>
              {label}
            </button>
          ))}
        </div>
        {incident && view === "group" && (
          <p className="graph__risk">
            Risk <b>{Math.round(incident.group.risk)}</b> out of 100
          </p>
        )}
      </div>
      {incident ? (
        <>
          <Caption incident={incident} view={view} />
          <GraphCanvas incident={incident} />
          <Legend view={view} />
        </>
      ) : (
        <p className="muted">Loading the incident.</p>
      )}
    </section>
  );
}
