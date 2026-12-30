import type { Incident, Node } from "../types";
import type { View } from "../data/store";
import { shortIp } from "../format";

export interface Point {
  x: number;
  y: number;
}
/** Where a node sits. `angle` points away from the group centre and places its label. */
export interface Placed extends Point {
  angle: number;
  tier: "grid" | "group" | "shared" | "context" | "hidden";
}

/** Sizes in the per-device view. The label is centred `labelY` below the centre of its circle. */
export interface GridMark {
  radius: number;
  fontSize: number;
  labelY: number;
}

export interface Layout {
  places: Map<string, Placed>;
  centre: Point;
  groupRadius: number;
  /** Null in the group view. */
  gridMark: GridMark | null;
}

/** Marks grow with the canvas, so a projector does not show laptop-sized dots. */
export const markScale = (width: number, height: number) =>
  Math.min(Math.max(Math.min(width / 700, height / 380), 1), 1.5);

const MAX_SHARED = 10;
const TAU = Math.PI * 2;

function byRank(a: Node, b: Node): number {
  return (a.baseline?.rank ?? Infinity) - (b.baseline?.rank ?? Infinity) || a.id.localeCompare(b.id);
}

/** Servers named in link evidence, strongest first. */
export function sharedServers(incident: Incident): string[] {
  const strength = new Map<string, number>();
  const eventDst = new Map(incident.events.map((event) => [event.id, event.dst]));
  for (const link of incident.links) {
    for (const item of link.evidence) {
      const servers = item.dst ? [item.dst] : item.event_ids.map((id) => eventDst.get(id));
      for (const dst of new Set(servers)) {
        if (dst) strength.set(dst, (strength.get(dst) ?? 0) + item.score);
      }
    }
  }
  return [...strength].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([dst]) => dst);
}

/** Advance width of one IBM Plex Mono character, in em. */
export const LABEL_CHAR = 0.6;
/** Clear pixels between rows, between a circle and its label, and between neighbouring labels. */
const GAP = { row: 3, label: 2, column: 4 };
const COMFORTABLE = { fontSize: 13, radius: 12 };
const LARGEST = { fontSize: 16, radius: 15 };
/** On a canvas too small even for these, marks overlap rather than vanish. */
const SMALLEST = { fontSize: 9, radius: 6 };

/** Finds the column count that leaves the circles and labels largest. On a tie, the squarest cells win. */
function fitGrid(count: number, characters: number, width: number, height: number) {
  let best = { columns: 1, rows: 1, ...SMALLEST, score: -Infinity, skew: Infinity };
  for (let columns = 1; columns <= count; columns += 1) {
    const rows = Math.ceil(count / columns);
    const [cellWidth, cellHeight] = [width / columns, height / rows];
    const fontSize = Math.min((cellWidth - GAP.column) / (characters * LABEL_CHAR), LARGEST.fontSize);
    const radius = Math.min((cellHeight - GAP.row - GAP.label - fontSize) / 2, LARGEST.radius);
    const score = Math.min(fontSize / COMFORTABLE.fontSize, radius / COMFORTABLE.radius);
    const skew = Math.abs(Math.log(cellWidth / cellHeight));
    if (score > best.score || (score === best.score && skew < best.skew)) {
      best = { columns, rows, fontSize, radius, score, skew };
    }
  }
  return {
    columns: best.columns,
    rows: best.rows,
    fontSize: Math.max(best.fontSize, SMALLEST.fontSize),
    radius: Math.max(best.radius, SMALLEST.radius),
  };
}

/** Per-device view: a ranked grid. It draws no relationships because the baseline sees none. */
function gridLayout(incident: Incident, width: number, height: number) {
  const devices = incident.nodes.filter((node) => node.role === "device").sort(byRank);
  const characters = Math.max(1, ...devices.map((node) => shortIp(node.id).length));
  const { columns, rows, fontSize, radius } = fitGrid(devices.length, characters, width, height);
  const gridMark: GridMark = { radius, fontSize, labelY: radius + GAP.label + fontSize / 2 };
  // The circle and its label are centred in the cell as one block.
  const circleY = (height / rows - GAP.label - fontSize) / 2;
  const places = new Map<string, Placed>();
  devices.forEach((node, i) => {
    places.set(node.id, {
      x: ((i % columns) + 0.5) * (width / columns),
      y: Math.floor(i / columns) * (height / rows) + circleY,
      angle: Math.PI / 2,
      tier: "grid",
    });
  });
  for (const node of incident.nodes) {
    if (node.role === "server") places.set(node.id, { x: width / 2, y: height / 2, angle: 0, tier: "hidden" });
  }
  return { places, gridMark };
}

/** Group view: the group in the middle, what it shares around it, everything else at the edge. */
function groupLayout(incident: Incident, width: number, height: number): Layout {
  const centre = { x: width / 2, y: height / 2 };
  const places = new Map<string, Placed>();
  const known = new Set(incident.nodes.map((node) => node.id));
  const members = incident.group.device_ids.filter((id) => known.has(id));
  const scale = markScale(width, height);
  const groupRadius = Math.min(Math.max(58, members.length * 11) * scale, Math.min(width, height) * 0.24);

  const ring = (ids: string[], rx: number, ry: number, start: number, tier: Placed["tier"]) =>
    ids.forEach((id, i) => {
      const angle = start + (i / ids.length) * TAU;
      places.set(id, {
        x: centre.x + rx * Math.cos(angle),
        y: centre.y + ry * Math.sin(angle),
        angle,
        tier,
      });
    });

  ring(members, groupRadius, groupRadius, -Math.PI / 2, "group");
  const shared = sharedServers(incident)
    .filter((id) => known.has(id) && !places.has(id))
    .slice(0, MAX_SHARED);
  ring(
    shared,
    Math.max(groupRadius + 90, width * 0.27),
    Math.max(groupRadius + 40, height * 0.33),
    shared.length === 2 ? 0 : -Math.PI / 2 + Math.PI / Math.max(shared.length, 2),
    "shared",
  );
  const rest = incident.nodes.filter((node) => !places.has(node.id)).map((node) => node.id);
  ring(rest, width / 2 - 14, height / 2 - 14, 0, "context");
  return { places, centre, groupRadius, gridMark: null };
}

export function layoutGraph(incident: Incident, view: View, width: number, height: number): Layout {
  const group = groupLayout(incident, width, height);
  return view === "group" ? group : { ...group, ...gridLayout(incident, width, height) };
}
