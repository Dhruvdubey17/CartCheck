// Turns the API's cents, dates and price sources into the words the page prints.

export function dollars(cents: number): string {
  const sign = cents < 0 ? "-" : "";
  const whole = Math.floor(Math.abs(cents) / 100);
  const rest = String(Math.abs(cents) % 100).padStart(2, "0");
  return `${sign}$${whole}.${rest}`;
}

// The API sends dates as YYYY-MM-DD. Read them as local days, not UTC midnight, so a date never
// slips back a day in Boston.
export function day(iso: string): string {
  const [year, month, date] = iso.split("-").map(Number);
  return new Date(year, month - 1, date).toLocaleDateString("en-US", {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

export function seen(source: string, daysOld: number | null): string {
  if (!source.startsWith("seen ") || daysOld === null) {
    return source;
  }
  const ago = daysOld === 0 ? "today" : daysOld === 1 ? "yesterday" : `${daysOld} days ago`;
  return `seen ${ago} ${source.slice("seen ".length)}`;
}

export type Freshness = "here" | "chain" | "estimate";

export function freshness(source: string): Freshness {
  if (source === "seen here") {
    return "here";
  }
  if (source.startsWith("seen at another")) {
    return "chain";
  }
  return "estimate";
}

export type Link = { person: string; key: string };

// The personal link carries the key in its fragment, which the browser never sends to a server.
export function readLink(hash: string): Link | null {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const person = params.get("person");
  const key = params.get("key");
  if (!person || !key) {
    return null;
  }
  return { person, key };
}
