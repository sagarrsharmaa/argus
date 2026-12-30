import type { ReactNode } from "react";
import type { Verdict } from "../types";

/** One drawing style for every small picture: a 32 unit box, a 2.6 line and round ends. */
const DRAWINGS = {
  speak: (
    <>
      <path d="M5 12.5v7h5l7 5.5v-18l-7 5.5Z" />
      <path d="M21.5 12a6 6 0 0 1 0 8M25 8.5a11 11 0 0 1 0 15" />
    </>
  ),
  stop: <rect x="8" y="8" width="16" height="16" rx="3" />,
  clock: (
    <>
      <circle cx="16" cy="17" r="10.5" />
      <path d="M16 11v6l4 3M13 3h6" />
    </>
  ),
  place: (
    <>
      <path d="M16 28.5s-9-8.2-9-15.3a9 9 0 0 1 18 0c0 7.1-9 15.3-9 15.3Z" />
      <circle cx="16" cy="13" r="3.2" />
    </>
  ),
  flood: (
    <>
      <circle cx="25" cy="16" r="3.5" />
      <path d="M4 7l13 6M4 16h13M4 25l13-6" />
      <path d="M13.5 8.5 17 13l-5.5.7M13.5 23.5 17 19l-5.5-.7" />
    </>
  ),
  size: (
    <>
      <rect x="5" y="9" width="9" height="14" rx="2" />
      <rect x="18" y="9" width="9" height="14" rx="2" />
      <path d="M5 28h22" />
    </>
  ),
  tick: <path d="m7 17 6 6 12-14" />,
  cross: <path d="M9 9l14 14M23 9 9 23" />,
  question: (
    <>
      <path d="M11 12.5a5 5 0 1 1 7.2 4.5c-1.6.9-2.2 1.7-2.2 3.5" />
      <path d="M16 25.5v.1" />
    </>
  ),
  alert: <path d="M16 8v10M16 23.9v.1" />,
  bellOff: (
    <>
      <path d="M9 21.5c1.5-1.5 1.5-4 1.5-7a5.5 5.5 0 0 1 11 0c0 3 0 5.5 1.5 7ZM14.5 25.5h3" />
      <path d="M7 7l18 18" />
    </>
  ),
  plug: (
    <>
      <path d="M12 4v7M20 4v7M8.5 11h15v4a7.5 7.5 0 0 1-15 0ZM16 22.5V29" />
    </>
  ),
  university: (
    <>
      <path d="M4 13 16 5l12 8ZM7 26h18M4.5 28h23M8.5 14v11M13.5 14v11M18.5 14v11M23.5 14v11" />
    </>
  ),
  office: (
    <>
      <path d="M7 28V5h12v23M19 13h6v15M4 28h24M11 10h4M11 15h4M11 20h4" />
    </>
  ),
  document: (
    <>
      <path d="M8 4h11l6 6v18H8Z" />
      <path d="M12 14h9M12 19h9M12 24h5" />
    </>
  ),
  mic: (
    <>
      <rect x="12" y="4" width="8" height="14" rx="4" />
      <path d="M7 15a9 9 0 0 0 18 0M16 24v4" />
    </>
  ),
  search: (
    <>
      <circle cx="14" cy="14" r="8" />
      <path d="m20 20 7 7" />
    </>
  ),
  panel: (
    <>
      <path d="M5 10h22M5 22h22" />
      <circle cx="12" cy="10" r="3" />
      <circle cx="20" cy="22" r="3" />
    </>
  ),
  replay: (
    <>
      <path d="M7 16a9 9 0 1 0 3-6.7" />
      <path d="M10 4v5.5h5.5" />
    </>
  ),
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof DRAWINGS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="s-icon" viewBox="0 0 32 32" aria-hidden="true">
      {DRAWINGS[name]}
    </svg>
  );
}

/** Danger, false alarm and doubt differ by outline, drawing, colour and word, like road signs. */
const SIGNS: Record<Verdict | "none", { shape: ReactNode; icon: IconName }> = {
  coordinated_attack: { shape: <path d="M20 4h24l16 16v24L44 60H20L4 44V20Z" />, icon: "alert" },
  cleared: { shape: <circle cx="32" cy="32" r="28" />, icon: "bellOff" },
  needs_review: { shape: <rect x="11" y="11" width="42" height="42" rx="5" transform="rotate(45 32 32)" />, icon: "question" },
  none: { shape: <rect x="6" y="6" width="52" height="52" rx="12" />, icon: "cross" },
};

export function Sign({ kind }: { kind: Verdict | "none" }) {
  const { shape, icon } = SIGNS[kind];
  return (
    <svg className={`s-sign s-sign--${kind}`} viewBox="0 0 64 64" aria-hidden="true">
      {shape}
      <g className="s-sign__icon" transform="translate(10 10) scale(1.375)">
        {DRAWINGS[icon]}
      </g>
    </svg>
  );
}

/** A laptop. The bars on its screen show how much data it sent. */
export function Laptop({ bars = 0, children }: { bars?: number; children?: ReactNode }) {
  return (
    <svg className="s-laptop" viewBox="0 0 96 70" aria-hidden="true">
      <rect className="s-laptop__lid" x="16" y="3" width="64" height="46" rx="6" />
      <rect className="s-laptop__screen" x="21" y="8" width="54" height="36" rx="3" />
      {[0, 1, 2, 3, 4].slice(0, bars).map((i) => (
        <rect key={i} className="s-laptop__bar" x={27 + i * 9} y={33 - i * 5} width="6" height={6 + i * 5} rx="1.5" />
      ))}
      {children}
      <path className="s-laptop__base" d="M7 53h82l4 7a4 4 0 0 1-3.5 6h-83A4 4 0 0 1 3 60Z" />
      <path className="s-laptop__notch" d="M39 57h18" />
    </svg>
  );
}

export function Mark() {
  return (
    <svg className="s-mark" viewBox="0 0 40 40" aria-hidden="true">
      <circle cx="17" cy="17" r="12" />
      <path d="m26 26 10 10" />
      <circle className="s-mark__dot" cx="12.5" cy="19" r="2.6" />
      <circle className="s-mark__dot" cx="21.5" cy="19" r="2.6" />
      <circle className="s-mark__dot" cx="17" cy="11.5" r="2.6" />
    </svg>
  );
}

/** The campus at the end of the story, drawn as flat shapes that sit on the bottom edge. */
export function Campus() {
  return (
    <svg className="s-campus" viewBox="0 0 1440 300" preserveAspectRatio="xMidYMax slice" aria-hidden="true">
      <path className="s-campus__far" d="M0 210c120-40 240-46 360-18s250 30 380-4 270-44 400-14 220 30 300 10v116H0Z" />
      <g transform="translate(-380 54) scale(0.8)">
        <g className="s-campus__hall">
          <path d="M980 270V150h300v120Z" />
          <path d="M968 152 1130 84l162 68Z" />
          <path d="M1096 100V44h68v56ZM1088 46l42-34 42 34Z" />
          <path d="M900 270v-84h80v84ZM1280 270v-84h84v84Z" />
        </g>
        <path
          className="s-campus__light"
          d="M1010 176h18v34h-18ZM1052 176h18v34h-18ZM1192 176h18v34h-18ZM1234 176h18v34h-18ZM1108 270v-56a22 22 0 0 1 44 0v56ZM922 208h14v24h-14ZM948 208h14v24h-14ZM1302 208h14v24h-14ZM1330 208h14v24h-14Z"
        />
        <circle className="s-campus__light" cx="1130" cy="70" r="12" />
      </g>
      <g className="s-campus__tree">
        <path d="M846 270v-40h8v40ZM1392 270v-46h8v46ZM74 270v-50h8v50ZM196 270v-34h8v34Z" />
        <circle cx="850" cy="212" r="34" />
        <circle cx="1396" cy="204" r="40" />
        <circle cx="78" cy="198" r="44" />
        <circle cx="200" cy="222" r="28" />
      </g>
      <path className="s-campus__ground" d="M0 262c240-14 480-10 720 0s480 8 720-4v42H0Z" />
    </svg>
  );
}
