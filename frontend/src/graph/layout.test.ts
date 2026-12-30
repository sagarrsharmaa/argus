import { describe, expect, it } from "vitest";
import campus from "../../../data/incidents/campus-52.json";
import abuse from "../../../data/incidents/office-abuse.json";
import update from "../../../data/incidents/office-update.json";
import { shortIp } from "../format";
import type { Incident } from "../types";
import { LABEL_CHAR, layoutGraph } from "./layout";

const INCIDENTS = [campus, abuse, update] as unknown as Incident[];
/** The smallest canvas the page gives the graph at each screen size, which is after a run. */
const CANVAS = [
  ["1440x900", 396, 285],
  ["1920x1080", 543, 357],
  ["390x844", 324, 400],
] as const;

interface Box {
  name: string;
  left: number;
  right: number;
  top: number;
  bottom: number;
}

function boxes(incident: Incident, width: number, height: number) {
  const { places, gridMark } = layoutGraph(incident, "device", width, height);
  const { radius, fontSize, labelY } = gridMark!;
  const box = (name: string, x: number, y: number, halfWidth: number, halfHeight: number): Box => ({
    name,
    left: x - halfWidth,
    right: x + halfWidth,
    top: y - halfHeight,
    bottom: y + halfHeight,
  });
  const drawn = [...places].filter(([, place]) => place.tier === "grid");
  return {
    gridMark: gridMark!,
    drawn: drawn.flatMap(([id, { x, y }]) => [
      box(`circle ${id}`, x, y, radius, radius),
      box(`label ${id}`, x, y + labelY, (shortIp(id).length * LABEL_CHAR * fontSize) / 2, fontSize / 2),
    ]),
  };
}

const overlap = (a: Box, b: Box) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

describe.each(CANVAS)("per-device grid at %s", (_screen, width, height) => {
  it.each(INCIDENTS.map((incident) => [incident.id, incident] as const))(
    "keeps every circle and label of %s apart, inside and readable",
    (_id, incident) => {
      const { drawn, gridMark } = boxes(incident, width, height);
      expect(drawn).toHaveLength(2 * incident.nodes.filter((node) => node.role === "device").length);
      const clashes = drawn.flatMap((a, i) =>
        drawn.slice(i + 1).flatMap((b) => (overlap(a, b) ? [`${a.name} and ${b.name}`] : [])),
      );
      expect(clashes).toEqual([]);
      for (const box of drawn) {
        expect(box.left, box.name).toBeGreaterThanOrEqual(0);
        expect(box.right, box.name).toBeLessThanOrEqual(width);
        expect(box.top, box.name).toBeGreaterThanOrEqual(0);
        expect(box.bottom, box.name).toBeLessThanOrEqual(height);
      }
      expect(gridMark.fontSize).toBeGreaterThanOrEqual(12);
      expect(gridMark.radius).toBeGreaterThanOrEqual(10);
    },
  );
});
