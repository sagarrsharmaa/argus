import { useMemo } from "react";
import { useLit } from "../data/lit";
import { useRoving } from "../data/roving";
import { useArgus } from "../data/store";
import { bytes, clock, parseTime, plural, shortIp } from "../format";
import type { FlowEvent, Incident } from "../types";
import "./timeline.css";

interface Bar {
  event: FlowEvent;
  left: number;
  width: number;
  startsBefore: boolean;
  shared: boolean;
}
interface Lane {
  device: string;
  bars: Bar[];
}

/** One lane for each group device. Bars are clipped to the window, in percent of its width. */
export function buildLanes(incident: Incident): Lane[] {
  const start = parseTime(incident.window_start);
  const span = Math.max(parseTime(incident.window_end) - start, 1);
  const shared = new Set(incident.links.flatMap((link) => link.evidence.flatMap((item) => item.event_ids)));
  const percent = (ms: number) => Math.min(Math.max(((ms - start) / span) * 100, 0), 100);
  return incident.group.device_ids.map((device) => ({
    device,
    bars: incident.events
      .filter((event) => event.src === device)
      .map((event) => {
        const from = parseTime(event.first_seen);
        const left = percent(from);
        return {
          event,
          left,
          width: percent(parseTime(event.last_seen)) - left,
          startsBefore: from < start,
          shared: shared.has(event.id),
        };
      })
      .sort((a, b) => Number(a.shared) - Number(b.shared)),
  }));
}

function describe({ event, startsBefore }: Bar): string {
  return [
    `${event.id}: ${event.src} to ${event.dst} on ${event.service}`,
    `${clock(event.first_seen)} to ${clock(event.last_seen)}${startsBefore ? " (began before this window)" : ""}`,
    `${plural(event.flows, "flow")}, ${bytes(event.bytes_out)} sent, ${bytes(event.bytes_in)} received`,
  ].join("\n");
}

export function Timeline() {
  const { incident, analysis, highlight, setHighlight } = useArgus();
  const lit = useLit();
  const lanes = useMemo(() => (incident ? buildLanes(incident) : []), [incident]);
  const steps = analysis.argus.result?.timeline ?? [];
  const laneKeys = useRoving(
    lanes.flatMap(({ device, bars }) => [device, ...bars.filter((bar) => bar.shared).map((bar) => bar.event.id)]),
  );
  const stepKeys = useRoving(steps.map((_, i) => `${i}`));
  if (!incident) return <section className="panel timeline" aria-label="Timeline" />;

  const start = parseTime(incident.window_start);
  const end = parseTime(incident.window_end);
  const toggle = (id: string) => setHighlight(highlight.has(id) ? [] : [id]);
  const anyLit = incident.events.some((event) => lit.has(event.id));

  return (
    <section className="panel timeline" aria-label="Timeline">
      <div className="panel__head">
        <h2 className="panel__title">Timeline</h2>
        <ul className="legend">
          <li>
            <i className="key key--shared" /> Shared by linked devices
          </li>
          <li>
            <i className="key key--other" /> Other traffic
          </li>
        </ul>
      </div>
      <div className="timeline__body" data-steps={steps.length > 0}>
        <div
          className="lanes"
          role="group"
          aria-label="Traffic of each device. Arrow keys move between items."
          {...laneKeys.group}
        >
          {lanes.map(({ device, bars }) => (
            <div className="lane" key={device}>
              <button
                type="button"
                {...laneKeys.item(device)}
                className={lit.has(device) ? "lane__name is-highlighted" : "lane__name"}
                aria-pressed={highlight.has(device)}
                title={device}
                onClick={() => toggle(device)}
              >
                {shortIp(device)}
              </button>
              <div className="lane__track">
                {bars.map((bar) => (
                  <button
                    type="button"
                    key={bar.event.id}
                    className="bar"
                    data-shared={bar.shared}
                    data-before={bar.startsBefore}
                    data-lit={lit.has(bar.event.id)}
                    data-dim={anyLit && !lit.has(bar.event.id)}
                    {...(bar.shared ? laneKeys.item(bar.event.id) : { tabIndex: -1 })}
                    style={{ left: `${bar.left}%`, width: `${bar.width}%` }}
                    title={describe(bar)}
                    aria-label={describe(bar)}
                    aria-pressed={highlight.has(bar.event.id)}
                    onClick={() => toggle(bar.event.id)}
                  />
                ))}
              </div>
            </div>
          ))}
          <div className="axis" aria-hidden="true">
            {[0, 0.25, 0.5, 0.75, 1].map((part) => (
              <span key={part}>{clock(start + (end - start) * part)}</span>
            ))}
          </div>
        </div>
        {steps.length > 0 && (
          <ol className="steps" aria-label="Order of events chosen by the investigator" {...stepKeys.group}>
            {steps.map((step, i) => (
              <li key={`${step.event_id}${step.at}`}>
                <button type="button" {...stepKeys.item(`${i}`)} aria-pressed={highlight.has(step.event_id)} onClick={() => toggle(step.event_id)}>
                  <time className="mono">{clock(step.at)}</time>
                  <span>{step.text}</span>
                </button>
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
