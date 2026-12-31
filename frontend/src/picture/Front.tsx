/** One copy of the shop: lit when orders got through to the end, crossed out when not. */
export function Front({ works, untouched }: { works: boolean; untouched?: boolean }) {
  return (
    <svg
      className={`front${works ? "" : " front--down"}${untouched ? " front--untouched" : ""}`}
      viewBox="0 0 120 90"
      aria-hidden="true"
    >
      <path className="front__house" d="M10 34V86H110V34M4 32 14 6H106L116 32Z" />
      {works ? (
        <path className="front__light" d="M22 46H64V72H22ZM76 46H98V84H76Z" />
      ) : (
        <path className="front__cross" d="M47 47 73 73M73 47 47 73" />
      )}
    </svg>
  );
}
