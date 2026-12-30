/** Backend times are ISO without a zone. They are read as UTC so every browser shows the same clock. */
export function parseTime(iso: string): number {
  return Date.parse(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`);
}

export function clock(iso: string | number): string {
  const ms = typeof iso === "number" ? iso : parseTime(iso);
  return new Date(ms).toISOString().slice(11, 19);
}

export function bytes(value: number): string {
  if (value < 1000) return `${Math.round(value)} B`;
  const units = ["kB", "MB", "GB", "TB"];
  let scaled = value;
  let unit = "";
  for (const next of units) {
    if (scaled < 1000) break;
    scaled /= 1000;
    unit = next;
  }
  return `${scaled < 10 ? scaled.toFixed(1) : Math.round(scaled)} ${unit}`;
}

export const count = (value: number) => value.toLocaleString("en-US");

export const plural = (value: number, word: string) => `${count(value)} ${word}${value === 1 ? "" : "s"}`;

/** "147.32.84.192" becomes ".84.192". Full addresses are in the tooltip and accessible name. */
export function shortIp(ip: string): string {
  const parts = ip.split(".");
  return parts.length === 4 ? `.${parts[2]}.${parts[3]}` : ip;
}
