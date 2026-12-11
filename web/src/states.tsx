// The states every view shares: loading, too few receipts, and an error from the API.

import type { ApiError } from "./api";

export function Rows({ label }: { label: string }) {
  return (
    <section className="card loading" aria-busy="true" aria-label={label}>
      <span className="skeleton wide" />
      <span className="skeleton" />
      <span className="skeleton" />
      <span className="skeleton short" />
    </section>
  );
}

export function Missing({ needed, onAdd }: { needed: number; onAdd: () => void }) {
  return (
    <section className="card notice">
      <h1>{needed === 1 ? "One more receipt" : `${needed} more receipts`} to go</h1>
      <p>
        CartCheck learns how fast you use each staple from your own receipts, and it needs 10 before it can
        guess. Snap the ones you have.
      </p>
      <button className="button primary" onClick={onAdd}>
        Add receipts
      </button>
    </section>
  );
}

export function Problem({ error, onAdd }: { error: ApiError; onAdd: () => void }) {
  if (error.receiptsNeeded) {
    return <Missing needed={error.receiptsNeeded} onAdd={onAdd} />;
  }
  return (
    <section className="card notice problem" role="alert">
      <h1>Can't show this yet</h1>
      <p>{error.message}</p>
    </section>
  );
}
