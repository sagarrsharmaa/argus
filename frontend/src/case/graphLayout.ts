import type { CausalEdge, CausalNode } from "../contract";
import type { Box } from "../map/layout";

export interface GraphLayout {
  /** From top to bottom, for narrow screens, instead of from left to right. */
  tall: boolean;
  width: number;
  height: number;
  boxes: Record<string, Box>;
}

/** Room for a label of three lines and its time. */
const NODE = { width: 116, height: 84 };
const GAP = { x: 34, y: 12, loop: 58 };
const LEAST = { width: 5 * 116 + 4 * 34, main: 226 };
const TALL = { width: 368, step: NODE.height + 40 };

/** Causes first, customers last, and the loop beside the service it goes round. */
export function graphLayout(nodes: CausalNode[], edges: CausalEdge[], tall: boolean): GraphLayout {
  const row = nodes.filter((node) => node.kind !== "loop");
  const inRow = new Set(row.map((node) => node.id));
  const forward = edges.filter((edge) => !edge.loop && inRow.has(edge.source) && inRow.has(edge.target));

  const depth: Record<string, number> = Object.fromEntries(row.map((node) => [node.id, 0]));
  // As many rounds as there are nodes, which also ends if the edges ever form a circle.
  for (let round = 1; round < row.length; round++) {
    for (const { source, target } of forward) {
      depth[target] = Math.min(row.length - 1, Math.max(depth[target]!, depth[source]! + 1));
    }
  }
  // What nothing leads to stands right before the first thing it leads to, so no arrow runs behind a box.
  for (const { id } of row) {
    const next = forward.filter((edge) => edge.source === id).map((edge) => depth[edge.target]!);
    if (next.length > 0 && !forward.some((edge) => edge.target === id)) depth[id] = Math.max(0, Math.min(...next) - 1);
  }
  const columns: CausalNode[][] = [];
  for (const node of row) (columns[depth[node.id]!] ??= []).push(node);
  const used = columns.filter(Boolean);

  const loops = nodes.filter((node) => node.kind === "loop");
  const partnerOf = (loop: CausalNode) =>
    edges.flatMap((edge) => (edge.source === loop.id ? [edge.target] : edge.target === loop.id ? [edge.source] : []));

  const tallest = Math.max(1, ...used.map((column) => column.length));
  if (tall) {
    const width = Math.max(TALL.width, tallest * (NODE.width + GAP.y) - GAP.y);
    const boxes: Record<string, Box> = {};
    used.forEach((column, i) => {
      column.forEach((node, j) => {
        // A lone node stands left of the middle, which leaves room for the loop.
        const x = column.length === 1 ? 20 : (width * (j + 0.5)) / column.length - NODE.width / 2;
        boxes[node.id] = { x, y: i * TALL.step, ...NODE };
      });
    });
    loops.forEach((loop, i) => {
      const beside = partnerOf(loop).flatMap((id) => boxes[id] ?? [])[0];
      boxes[loop.id] = { x: width - NODE.width - 20, y: beside?.y ?? (used.length + i) * TALL.step, ...NODE };
    });
    const bottom = Math.max(...Object.values(boxes).map((box) => box.y + box.height), 0);
    return { tall, width, height: bottom, boxes };
  }
  const main = Math.max(LEAST.main, tallest * NODE.height + (tallest - 1) * GAP.y);
  const width = Math.max(LEAST.width, used.length * (NODE.width + GAP.x) - GAP.x);
  const step = used.length > 1 ? (width - NODE.width) / (used.length - 1) : 0;
  const boxes: Record<string, Box> = {};
  used.forEach((column, i) => {
    column.forEach((node, j) => {
      const y = (main * (j + 0.5)) / column.length - NODE.height / 2;
      boxes[node.id] = { x: i * step, y, ...NODE };
    });
  });

  loops.forEach((loop, i) => {
    const beside = partnerOf(loop).flatMap((id) => boxes[id] ?? []);
    const x = beside.length > 0 ? beside.reduce((sum, box) => sum + box.x, 0) / beside.length : i * (NODE.width + GAP.x);
    // Below everything in its way, so that no arrow crosses a node.
    boxes[loop.id] = { x, y: main - (main - NODE.height) / 2 + GAP.loop, ...NODE };
  });
  const bottom = Math.max(main, ...Object.values(boxes).map((box) => box.y + box.height));
  return { tall, width, height: bottom, boxes };
}

/** An arrow from one node to the next one. */
export function arrow(from: Box, to: Box, tall: boolean): string {
  if (tall) {
    const x1 = from.x + from.width / 2;
    const y1 = from.y + from.height;
    const x2 = to.x + to.width / 2;
    const y2 = to.y - 3;
    const middle = (y1 + y2) / 2;
    return `M${x1} ${y1}C${x1} ${middle} ${x2} ${middle} ${x2} ${y2}`;
  }
  const x1 = from.x + from.width;
  const y1 = from.y + from.height / 2;
  const x2 = to.x - 3;
  const y2 = to.y + to.height / 2;
  const middle = (x1 + x2) / 2;
  return `M${x1} ${y1}C${middle} ${y1} ${middle} ${y2} ${x2} ${y2}`;
}

/** One half of the circle between a service and its loop. Each direction has its own side. */
export function halfLoop(from: Box, to: Box, tall: boolean): string {
  if (tall) {
    const right = from.x < to.x;
    const y1 = from.y + from.height / 2 + (right ? -18 : 18);
    const y2 = to.y + to.height / 2 + (right ? -18 : 18);
    const x1 = right ? from.x + from.width : from.x;
    const x2 = right ? to.x - 3 : to.x + to.width + 3;
    const bend = right ? -22 : 22;
    const third = (x2 - x1) / 3;
    return `M${x1} ${y1}C${x1 + third} ${y1 + bend} ${x2 - third} ${y2 + bend} ${x2} ${y2}`;
  }
  const down = from.y < to.y;
  const side = down ? 1 : -1;
  const start = from.x + from.width / 2 + side * 34;
  const end = to.x + to.width / 2 + side * 34;
  const y1 = down ? from.y + from.height : from.y;
  const y2 = down ? to.y - 3 : to.y + to.height + 3;
  const bend = side * 34;
  const third = (y2 - y1) / 3;
  return `M${start} ${y1}C${start + bend} ${y1 + third} ${end + bend} ${y2 - third} ${end} ${y2}`;
}
