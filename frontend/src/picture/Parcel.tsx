/** One order: a parcel that gets through, or a crossed-out one that does not. */
export function Parcel({ x, y, through, size = 1 }: { x: number; y: number; through: boolean; size?: number }) {
  return (
    <g className={through ? "order" : "order order--lost"} transform={`translate(${x} ${y}) scale(${size})`}>
      {through ? (
        <>
          <rect className="parcel" width="36" height="30" rx="3" />
          <path className="parcel__string" d="M0 9h36M18 0v9" />
        </>
      ) : (
        <path
          className="parcel--lost"
          d="M4.5 1.5h27a3 3 0 0 1 3 3v21a3 3 0 0 1-3 3h-27a3 3 0 0 1-3-3v-21a3 3 0 0 1 3-3zM11 8.5l14 13M25 8.5l-14 13"
        />
      )}
    </g>
  );
}

/** Ten orders side by side, for all of them. */
export function TenOrders({ through }: { through: number }) {
  return (
    <svg className="ten" viewBox="0 0 216 72" aria-hidden="true">
      {Array.from({ length: 10 }, (_, i) => (
        <Parcel key={i} x={(i % 5) * 45} y={Math.floor(i / 5) * 42} through={i < through} />
      ))}
    </svg>
  );
}
