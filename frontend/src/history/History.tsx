import { useState } from "react";
import type { History as Series, ShopEvent } from "../contract";
import { clock, count } from "../format";
import "./history.css";

const WIDTH = 1000;
const HEIGHT = 100;
const SHORTEST_S = 60;

/** The next round number above the largest value. */
export function roundTop(value: number): number {
  const power = 10 ** Math.floor(Math.log10(Math.max(1, value)));
  return [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((step) => step * power).find((top) => top >= value)!;
}

/** The area between two series, as one closed path. */
export function area(xs: number[], low: number[], high: number[]): string {
  if (xs.length < 2) return "";
  const point = (ys: number[], i: number) => `${xs[i]!.toFixed(1)} ${ys[i]!.toFixed(1)}`;
  const there = xs.map((_, i) => point(high, i));
  const back = xs.map((_, i) => point(low, i)).reverse();
  return `M${there.join("L")}L${back.join("L")}Z`;
}

export interface Mark {
  t_s: number;
  text: string;
  start: boolean;
}

/** When something was broken and when that ended. Faults that start together share one mark. */
export function faultMarks(events: ShopEvent[]): Mark[] {
  const marks: Mark[] = [];
  for (const { kind, t_s } of events) {
    const start = kind === "fault";
    if (!start && kind !== "fault_end") continue;
    if (marks.some((mark) => mark.start === start && Math.abs(mark.t_s - t_s) < 1)) continue;
    marks.push({ t_s, start, text: start ? "We broke it" : "It ended" });
  }
  return marks;
}

/** The widest label, as a share of the plot on a phone. */
const LABEL = 0.24;

/** For marks from left to right: the words right of the line, else left of it, else a row lower. */
export function placeLabels(xs: number[]): { left: boolean; row: number }[] {
  const taken: [row: number, from: number, to: number][] = [];
  return xs.map((x) => {
    const sides = x > 0.6 ? [true, false] : [false, true];
    for (const row of [0, 1, 2]) {
      for (const left of sides) {
        const from = left ? x - LABEL : x;
        const free = taken.every(([other, a, b]) => other !== row || from >= b || from + LABEL <= a);
        if (from < 0 || from + LABEL > 1 || !free) continue;
        taken.push([row, from, from + LABEL]);
        return { left, row };
      }
    }
    return { left: sides[0]!, row: 2 };
  });
}

interface Props {
  history: Series;
  events: ShopEvent[];
  /** When an approved change was made. */
  fixedAt: number | null;
}

export function History({ history, events, fixedAt }: Props) {
  const [pointed, setPointed] = useState<number | null>(null);
  const { t_s: times, ok_rps: ok, failed_rps: failed } = history;
  const from = times[0] ?? 0;
  const to = Math.max(times.at(-1) ?? 0, from + SHORTEST_S);
  const most = Math.max(0, ...times.map((_, i) => (ok[i] ?? 0) + (failed[i] ?? 0)));
  const top = roundTop(most * 1.2);
  const xOf = (time: number) => ((time - from) / (to - from)) * WIDTH;
  const yOf = (rps: number) => HEIGHT - (rps / top) * HEIGHT;
  const xs = times.map(xOf);
  const okLine = times.map((_, i) => yOf(ok[i] ?? 0));
  const allLine = times.map((_, i) => yOf((ok[i] ?? 0) + (failed[i] ?? 0)));
  const marks = [...faultMarks(events), ...(fixedAt === null ? [] : [{ t_s: fixedAt, text: "Fix made", start: true }])].filter(
    (mark) => mark.t_s >= from && mark.t_s <= to,
  );

  marks.sort((a, b) => a.t_s - b.t_s);
  const labels = placeLabels(marks.map((mark) => xOf(mark.t_s) / WIDTH));

  const last = times.length - 1;
  const shown = pointed === null ? last : Math.min(pointed, last);
  const reading = shown >= 0;

  const point = (event: React.PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    const time = from + ((event.clientX - box.left) / box.width) * (to - from);
    const after = times.findIndex((t) => t >= time);
    setPointed(after === -1 ? last : after);
  };

  return (
    <section className="history" aria-labelledby="history-title">
      <div className="history__head">
        <h2 id="history-title">Customer orders each second</h2>
        <p>
          <i className="key key--ok" /> Getting through {reading && <b>{count(ok[shown] ?? 0)}</b>}
        </p>
        <p>
          <i className="key key--failed" /> Failing {reading && <b>{count(failed[shown] ?? 0)}</b>}
        </p>
        <p className="history__at">{reading && `at ${clock(times[shown]!)}`}</p>
      </div>
      <div
        className="history__plot"
        onPointerMove={point}
        onPointerLeave={() => setPointed(null)}
        role="img"
        aria-label={
          reading
            ? `From ${clock(from)} to ${clock(times[last]!)}. At the end ${count(ok[last] ?? 0)} customer orders a second get through and ${count(failed[last] ?? 0)} fail.`
            : "No customer orders yet."
        }
      >
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" aria-hidden="true">
          <path className="history__ok" d={area(xs, xs.map(() => HEIGHT), okLine)} />
          <path className="history__failed" d={area(xs, okLine, allLine)} />
        </svg>
        <span className={`history__top${marks.some((mark) => xOf(mark.t_s) > WIDTH * 0.88) ? " history__top--left" : ""}`}>
          {count(top)}
        </span>
        {marks.map((mark, i) => (
          <span
            key={`${mark.t_s} ${mark.start}`}
            className={`fault-mark${mark.start ? "" : " fault-mark--end"}${labels[i]!.left ? " fault-mark--left" : ""}`}
            style={{ left: `${xOf(mark.t_s) / 10}%`, paddingTop: `${labels[i]!.row * 1.25}rem` }}
          >
            {mark.text}
          </span>
        ))}
        {pointed !== null && reading && <i className="history__cursor" style={{ left: `${xs[shown]! / 10}%` }} />}
      </div>
      <p className="history__axis" aria-hidden="true">
        <span>{clock(from)}</span>
        <span>{clock(to)}</span>
      </p>
    </section>
  );
}
