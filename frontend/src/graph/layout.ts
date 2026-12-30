import type { Incident, Node } from "../types";
import type { View } from "../data/store";

export interface Point {
  x: number;
  y: number;
}
/** Where a node sits. `angle` points away from the group centre and places its label. */
export interface Placed extends Point {
  angle: number;
  tier: "grid" | "group" | "shared" | "context" | "hidden";
}

export interface Layout {
  places: Map<string, Placed>;
  centre: Point;
  groupRadius: number;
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

/** Per-device view: a ranked grid. It draws no relationships because the baseline sees none. */
function gridLayout(incident: Incident, width: number, height: number): Map<string, Placed> {
  const devices = incident.nodes.filter((node) => node.role === "device").sort(byRank);
  const columns = Math.max(1, Math.ceil(Math.sqrt((devices.length * width) / Math.max(height, 1) / 1.25)));
  const rows = Math.max(1, Math.ceil(devices.length / columns));
  const places = new Map<string, Placed>();
  devices.forEach((node, i) => {
    places.set(node.id, {
      x: ((i % columns) + 0.5) * (width / columns),
      y: (Math.floor(i / columns) + 0.5) * (height / rows) - 7,
      angle: Math.PI / 2,
      tier: "grid",
    });
  });
  for (const node of incident.nodes) {
    if (node.role === "server") places.set(node.id, { x: width / 2, y: height / 2, angle: 0, tier: "hidden" });
  }
  return places;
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
  return { places, centre, groupRadius };
}

export function layoutGraph(incident: Incident, view: View, width: number, height: number): Layout {
  const group = groupLayout(incident, width, height);
  return view === "group" ? group : { ...group, places: gridLayout(incident, width, height) };
}
