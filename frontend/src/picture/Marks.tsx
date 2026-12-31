/** Most marks in one picture. */
const MOST = 40;
const COLUMNS = 10;
const ROWS = MOST / COLUMNS;
const LEAST_UNIT = 100;

/**
 * A waiting line as marks: how many fit, and how many are taken. One mark is 100 in the line, so that
 * a shorter line looks shorter. Only a line that is too long for the picture gets a larger unit.
 */
export function placesOf({ queue, queue_limit }: { queue: number; queue_limit: number }) {
  const unit = Math.max(LEAST_UNIT, Math.ceil(queue_limit / MOST / LEAST_UNIT) * LEAST_UNIT);
  const places = Math.min(MOST, Math.ceil(queue_limit / unit));
  const taken = queue < 1 ? 0 : Math.min(places, Math.max(1, Math.round(queue / unit)));
  return { unit, places, taken };
}

interface Props {
  x: number;
  y: number;
  pitch: number;
  taken: number;
  places: number;
  /** From the left and without the free places, to compare two lines. */
  flat?: boolean;
}

/** Four rows of ten. The line fills column by column from the right, where the work is done. */
export function Marks({ x, y, pitch, taken, places, flat }: Props) {
  return (
    <>
      {Array.from({ length: flat ? taken : places }, (_, i) => {
        const column = Math.floor(i / ROWS);
        const cx = x + (flat ? column : COLUMNS - 1 - column) * pitch + pitch / 2;
        const cy = y + (i % ROWS) * pitch + pitch / 2;
        return i < taken ? (
          <circle key={i} className="mark-taken" cx={cx} cy={cy} r={pitch * 0.36} />
        ) : (
          <circle key={i} className="mark-free" cx={cx} cy={cy} r={pitch * 0.09} />
        );
      })}
    </>
  );
}
