import { useId, type ReactNode } from "react";

/** What the detective is doing. The pose tells the state without any words. */
export type Pose = "look" | "point" | "think" | "unsure" | "happy" | "alert";

const EYES: Record<Pose, ReactNode> = {
  look: (
    <>
      <rect x="282" y="198" width="20" height="42" rx="10" />
    </>
  ),
  point: (
    <>
      <rect x="222" y="198" width="20" height="42" rx="10" />
      <rect x="290" y="198" width="20" height="42" rx="10" />
    </>
  ),
  think: (
    <>
      <rect x="218" y="188" width="20" height="30" rx="10" />
      <rect x="284" y="188" width="20" height="30" rx="10" />
    </>
  ),
  unsure: (
    <>
      <rect x="206" y="192" width="20" height="46" rx="10" />
      <rect x="272" y="212" width="26" height="14" rx="7" />
    </>
  ),
  happy: <path d="M198 228q18-34 36 0M266 228q18-34 36 0" />,
  alert: (
    <>
      <circle cx="216" cy="218" r="20" />
      <circle cx="284" cy="218" r="20" />
    </>
  ),
};

/** Sleeves are thick round strokes, so a shoulder, an elbow and a cuff come out of one line. */
function Arm({ path, cuff }: { path: string; cuff: string }) {
  return (
    <>
      <path className="robot__sleeve-edge" d={path} />
      <path className="robot__sleeve" d={path} />
      <path className="robot__cuff" d={cuff} />
    </>
  );
}

function Glass({ x, y, tilt }: { x: number; y: number; tilt: number }) {
  return (
    <g transform={`translate(${x} ${y}) rotate(${tilt})`}>
      <path className="robot__handle" d="M0 66v78" />
      <circle className="robot__lens" r="56" />
      <path className="robot__shine" d="M-36-14a38 38 0 0 1 26-24" />
      <circle className="robot__rim" r="60" />
    </g>
  );
}

function Hand({ x, y, children }: { x: number; y: number; children?: ReactNode }) {
  return (
    <g className="robot__hand" transform={`translate(${x} ${y})`}>
      {children}
      <circle r="27" />
    </g>
  );
}

/** Drawn under the lapels, which hide where a sleeve starts. */
const ARMS: Partial<Record<Pose, ReactNode>> = {
  look: <Arm path="M136 398Q24 470 98 366" cuff="M80 382 120 374" />,
  point: <Arm path="M364 398Q470 452 424 356" cuff="M404 372 444 366" />,
  think: <Arm path="M364 398Q440 470 308 376" cuff="M314 398 334 360" />,
  unsure: (
    <>
      <Arm path="M136 398Q30 462 56 374" cuff="M38 392 76 384" />
      <Arm path="M364 398Q470 462 444 374" cuff="M424 384 462 392" />
    </>
  ),
  happy: <Arm path="M364 398Q468 452 418 374" cuff="M398 390 438 384" />,
  alert: <Arm path="M364 398Q476 440 428 348" cuff="M408 366 448 362" />,
};

/** What each pose draws in front of the coat and the head. */
const FRONT: Record<Pose, ReactNode> = {
  look: (
    <>
      <Glass x={206} y={222} tilt={42} />
      {/* The eye seen through the glass is larger. */}
      <rect className="robot__eye" x="188" y="184" width="36" height="76" rx="18" />
      <Hand x={112} y={326}>
        <path className="robot__finger" d="M4-8l22-10M10 6l22-6" />
      </Hand>
    </>
  ),
  point: (
    <>
      <Hand x={420} y={320}>
        <path className="robot__finger" d="M2-10 14-62" />
      </Hand>
    </>
  ),
  think: (
    <>
      <Hand x={280} y={344}>
        <path className="robot__finger" d="M-8-12-24-34M8-16 6-38" />
      </Hand>
    </>
  ),
  unsure: (
    <>
      <Hand x={54} y={342}>
        <path className="robot__finger" d="M-10-10-28-30M4-14v-24" />
      </Hand>
      <Hand x={446} y={342}>
        <path className="robot__finger" d="M10-10 28-30M-4-14v-24" />
      </Hand>
      <g className="robot__note robot__note--unsure">
        <circle cx="414" cy="120" r="46" />
        <path d="M400 110a15 15 0 1 1 21 14c-5 3-7 5-7 11M414 149v.1" />
      </g>
    </>
  ),
  happy: (
    <>
      <Hand x={414} y={340}>
        <path className="robot__finger" d="M-6-14-10-52" />
        <path className="robot__fold" d="M-2-6h22M0 6h20" />
      </Hand>
    </>
  ),
  alert: (
    <>
      <Hand x={426} y={312}>
        <path className="robot__finger" d="M-16-12-24-42M-2-16-4-52M12-12 18-44M24 2l22-14" />
      </Hand>
      <g className="robot__note robot__note--alert">
        <path d="M66 74h50l34 34v50l-34 34H66l-34-34v-50Z" />
        <path className="robot__bang" d="M91 104v34M91 162v.1" />
      </g>
    </>
  ),
};

/**
 * The ARGUS detective, drawn in layers from back to front. Without `detective` it is the same robot
 * with no hat and coat: the ordinary AI, which really is the same model.
 */
export function Robot({ pose, detective = true }: { pose: Pose; detective?: boolean }) {
  const id = useId();
  const url = (name: string) => `url(#${id}${name})`;
  return (
    <svg className={`robot robot--${pose}`} viewBox="0 0 500 520" preserveAspectRatio="xMidYMax meet" aria-hidden="true">
      <defs>
        <linearGradient id={`${id}shell`} x1="0.2" y1="0" x2="0.8" y2="1">
          <stop offset="0" stopColor="#ffffff" />
          <stop offset="0.55" stopColor="#ddd9f8" />
          <stop offset="1" stopColor="#9d97d6" />
        </linearGradient>
        <linearGradient id={`${id}coat`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#7d74bd" />
          <stop offset="1" stopColor="#433b7c" />
        </linearGradient>
        <linearGradient id={`${id}hat`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#8b82cb" />
          <stop offset="1" stopColor="#4a4187" />
        </linearGradient>
        <radialGradient id={`${id}visor`} cx="0.35" cy="0.25" r="0.9">
          <stop offset="0" stopColor="#24306f" />
          <stop offset="1" stopColor="#070b22" />
        </radialGradient>
        <filter id={`${id}glow`} x="-60%" y="-60%" width="220%" height="220%">
          <feGaussianBlur stdDeviation="7" result="blur" />
          <feMerge>
            <feMergeNode in="blur" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>

      {/* Body */}
      <path d="M210 300h80v60h-80Z" fill="#5a5596" />
      {detective ? (
        <>
          <path d="M66 520c2-86 26-150 92-172l92 26 92-26c66 22 90 86 92 172Z" fill={url("coat")} />
          <path className="robot__seam" d="M250 380v140M118 520c2-36 6-62 14-84M382 520c-2-36-6-62-14-84" />
          <path d="M204 340h92l-46 76Z" fill="#141a45" />
          <path d="M236 346h28l8 18-22 60-22-60Z" fill="#b8f24a" />
          {ARMS[pose]}
          <path className="robot__lapel" d="M150 296 116 352l70 20-14 26 78 62-24-76-34-60Z" />
          <path className="robot__lapel robot__lapel--far" d="M350 296l34 56-70 20 14 26-78 62 24-76 34-60Z" />
          <g className="robot__button">
            <circle cx="222" cy="484" r="8" />
            <circle cx="278" cy="484" r="8" />
          </g>
        </>
      ) : (
        <>
          <path d="M112 520c0-92 40-160 138-160s138 68 138 160Z" fill={url("shell")} />
          <circle cx="250" cy="446" r="24" fill="#5a5596" />
          <circle cx="250" cy="446" r="11" fill="#8fd9ff" />
        </>
      )}

      {/* Head */}
      <rect x="112" y="186" width="42" height="72" rx="20" fill="#8a84c6" />
      <rect x="346" y="186" width="42" height="72" rx="20" fill="#6d66ab" />
      <rect x="130" y="112" width="240" height="216" rx="98" fill={url("shell")} />
      <rect x="156" y="152" width="188" height="130" rx="62" fill={url("visor")} />
      <path className="robot__visor-shine" d="M182 190q10-22 36-24" />
      <g className="robot__eye" filter={url("glow")}>
        {EYES[pose]}
      </g>
      {!detective && (
        <>
          <path className="robot__aerial" d="M250 112V70" />
          <circle cx="250" cy="60" r="14" fill="#8fd9ff" />
        </>
      )}

      {/* Hat: crown, band, then the brim in front of the forehead */}
      {detective && (
        <g transform="rotate(-6 250 130)">
          <path d="M148 134c4-66 20-116 58-122 18-3 28 12 44 12s28-15 46-12c38 6 52 56 56 122Z" fill={url("hat")} />
          <path className="robot__dent" d="M250 26c-4 20-4 34 0 52" />
          <path d="M148 134c1-14 2-24 4-36 64 16 132 16 196 0 2 12 3 22 4 36Z" fill="#b8f24a" />
          <path d="M66 140c30-16 70-14 184-14s154-2 184 14c10 6 4 18-10 22-52 16-296 16-348 0-14-4-20-16-10-22Z" fill={url("hat")} />
          <path className="robot__brim" d="M76 152c60 16 288 16 348 0" />
        </g>
      )}

      {detective && FRONT[pose]}
    </svg>
  );
}
