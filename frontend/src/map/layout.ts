import type { EdgeInfo, ServiceInfo } from "../contract";

export const USERS = "users";

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Layout {
  kind: "wide" | "tall";
  width: number;
  height: number;
  boxes: Record<string, Box>;
}

const WIDE = { width: 1040, height: 440, users: 120, box: 166, boxHeight: 132, margin: 2 };
const TALL = { width: 358, indent: 26, boxHeight: 106, pitch: 138, top: 14 };

/** How many calls away from the shoppers each service is. The API has no circles, and the bound survives one. */
export function depths(services: ServiceInfo[], edges: EdgeInfo[]): Record<string, number> {
  const depth: Record<string, number> = { [USERS]: 0 };
  for (let round = 0; round < services.length; round++) {
    for (const { source, target } of edges) {
      const from = depth[source];
      if (from !== undefined) depth[target] = Math.max(depth[target] ?? 0, from + 1);
    }
  }
  for (const { name } of services) depth[name] ??= 1;
  return depth;
}

/** Left to right, one column for each step away from the shoppers. A lone service lines up with its caller. */
export function wideLayout(services: ServiceInfo[], edges: EdgeInfo[]): Layout {
  const { width, height, users, box, boxHeight, margin } = WIDE;
  const depth = depths(services, edges);
  const columns: string[][] = [];
  // In the order of the calls, so that lines from one service do not cross.
  const names = new Set([...edges.map((edge) => edge.target), ...services.map((service) => service.name)]);
  for (const name of names) (columns[depth[name]!] ??= []).push(name);
  const last = Math.max(1, columns.length - 1);
  const gap = (width - 2 * margin - users - last * box) / last;
  const boxes: Record<string, Box> = {
    [USERS]: { x: margin, y: (height - boxHeight) / 2, width: users, height: boxHeight },
  };
  columns.forEach((names, column) => {
    const x = margin + users + gap + (column - 1) * (box + gap);
    names.forEach((name, row) => {
      const caller = edges.find((edge) => edge.target === name)?.source;
      const beside = caller === undefined ? undefined : boxes[caller];
      const even = (height * (row + 0.5)) / names.length - boxHeight / 2;
      const y = names.length === 1 && beside ? beside.y : even;
      boxes[name] = { x, y, width: box, height: boxHeight };
    });
  });
  return { kind: "wide", width, height, boxes };
}

/** One below the other, each service indented under the one that calls it. For narrow screens. */
export function tallLayout(services: ServiceInfo[], edges: EdgeInfo[]): Layout {
  const { width, indent, boxHeight, pitch, top } = TALL;
  const depth = depths(services, edges);
  const order: string[] = [];
  const visit = (name: string) => {
    if (order.includes(name)) return;
    order.push(name);
    for (const edge of edges) if (edge.source === name) visit(edge.target);
  };
  visit(USERS);
  for (const { name } of services) visit(name);
  const boxes: Record<string, Box> = {};
  order.forEach((name, row) => {
    const x = 2 + (depth[name] ?? 1) * indent;
    boxes[name] = { x, y: top + row * pitch, width: width - x - 2, height: boxHeight };
  });
  return { kind: "tall", width, height: top + order.length * pitch, boxes };
}

/** Pixels for each request a second. The scale never changes, so a thicker line is always more traffic. */
const SCALE = { wide: 0.0085, tall: 0.0045 };
const THICKEST = { wide: 40, tall: 19 };

export interface Band {
  first: number;
  retry: number;
}

/** The thickness of the first tries and of the retries. Both together are all the traffic on the line. */
export function bands(kind: Layout["kind"], attemptsRps: number, retryRps: number): Band {
  const retries = Math.min(Math.max(0, retryRps), attemptsRps);
  const scale = Math.min(SCALE[kind], THICKEST[kind] / Math.max(1, attemptsRps));
  const thick = (rps: number) => (rps < 0.5 ? 0 : Math.max(1.5, rps * scale));
  return { first: thick(attemptsRps - retries), retry: thick(retries) };
}

const CURVE_STEPS = 20;

/** The path of a line. `shift` moves it sideways, so that two bands lie next to each other. */
export function path(layout: Layout, from: Box, to: Box, port: number, shift: number): string {
  if (layout.kind === "wide") {
    const x = from.x + from.width;
    const y = from.y + from.height / 2 + port;
    const across = to.x - x;
    const down = to.y + to.height / 2 - y;
    // A smooth step from one height to the other, moved along its normal so that a steep part keeps its thickness.
    const points = Array.from({ length: CURVE_STEPS + 1 }, (_, i) => {
      const t = i / CURVE_STEPS;
      const slope = (down * 6 * t * (1 - t)) / across;
      const length = Math.hypot(1, slope);
      const px = x + across * t - (shift * slope) / length;
      const py = y + down * t * t * (3 - 2 * t) + shift / length;
      return `${px.toFixed(1)} ${py.toFixed(1)}`;
    });
    return `M${points.join("L")}`;
  }
  const x1 = from.x + 12 + shift;
  const y2 = to.y + to.height / 2 - shift;
  return `M${x1} ${from.y + from.height}V${y2}H${to.x}`;
}
