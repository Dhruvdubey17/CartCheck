// Talks to CartCheck's JSON API on the same Mac. Every request names the person and carries their key.

import type { Link } from "./format";

export type Status = { person: string; receipts: number; receipts_needed: number };

export type NeedItem = {
  item_id: string;
  name: string;
  packs: number;
  run_out: string;
  low: string;
  high: string;
};
export type Needs = { on: string; items: NeedItem[]; left_out: number };

export type PlanLine = {
  item_id: string;
  name: string;
  cents: number;
  low_cents: number;
  high_cents: number;
  source: string;
  last_seen: string | null;
  days_old: number | null;
};
export type Stop = {
  chain: string;
  branch: string;
  delivered_by: string;
  subtotal_cents: number;
  fee_cents: number;
  lines: PlanLine[];
};
export type Plan = {
  on: string;
  stops: Stop[];
  total_cents: number;
  low_cents: number;
  high_cents: number;
  time_cents: number;
  max_stops: number;
  one_more_stop_saves_cents: number | null;
  single_store: { chain: string; branch: string; total_cents: number } | null;
};

export type ReadLine = { name: string; price_cents: number; item_id: string };
export type ReceiptResult =
  | {
      saved: true;
      chain: string;
      branch: string;
      bought_on: string;
      total_cents: number;
      lines: ReadLine[];
      note: string;
    }
  | { saved: false; error: string };

// Carries the server's own sentence, which already says what to do next.
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly receiptsNeeded: number | null,
  ) {
    super(message);
  }
}

export async function call<T>(link: Link, path: string, init: RequestInit = {}): Promise<T> {
  const url = `/api/${path}${path.includes("?") ? "&" : "?"}person=${encodeURIComponent(link.person)}`;
  const headers = { ...init.headers, Authorization: `Bearer ${link.key}` };
  let response: Response;
  try {
    response = await fetch(url, { ...init, headers });
  } catch {
    throw new ApiError(0, "Can't reach CartCheck. Is the Mac that runs it awake and on this Wi-Fi?", null);
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = body.error ?? `CartCheck answered ${response.status}.`;
    throw new ApiError(response.status, message, body.receipts_needed ?? null);
  }
  return body as T;
}
