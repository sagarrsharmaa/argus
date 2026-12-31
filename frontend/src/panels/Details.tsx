interface Props {
  /** Stands next to what opens the details. */
  beside?: React.ReactNode;
  children: React.ReactNode;
}

/** Everything that is not needed to follow the story. Closed until somebody asks for it. */
export function Details({ beside, children }: Props) {
  return (
    <div className="under">
      <details className="details">
        <summary>
          <span className="details__show">Show details</span>
          <span className="details__hide">Hide details</span>
        </summary>
        <div className="details__body">{children}</div>
      </details>
      {beside}
    </div>
  );
}
