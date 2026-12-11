// What runs out before the shop after next, each with a stamped due date. "Still have some" renews it.

import { useState } from "react";
import { ApiError, call, type NeedItem, type Needs } from "./api";
import { day, type Link } from "./format";
import { Missing, Problem, Rows } from "./states";
import { useCall } from "./useCall";

type Props = { link: Link; reload: number; needed: number; onAdd: () => void };

export function NeedsView({ link, reload, needed, onAdd }: Props) {
  const [renewals, setRenewals] = useState(0);
  const [earlier, setEarlier] = useState<Record<string, string>>({}); // item -> the date it had before renewing
  const needs = useCall<Needs>(link, "needs", reload + renewals);
  if (needed > 0) {
    return <Missing needed={needed} onAdd={onAdd} />;
  }
  if (needs.state === "loading" && renewals === 0) {
    return <Rows label="Checking what runs out" />;
  }
  if (needs.state === "failed") {
    return <Problem error={needs.error} onAdd={onAdd} />;
  }
  if (needs.state === "loading") {
    return <Rows label="Checking what runs out" />;
  }

  const renew = async (item: NeedItem) => {
    await call(link, `have?item=${encodeURIComponent(item.item_id)}`, { method: "POST" });
    setEarlier({ ...earlier, [item.item_id]: item.run_out });
    setRenewals((n) => n + 1);
  };

  const { items, left_out, on } = needs.data;
  return (
    <>
      <section className="summary">
        <h1>Running low by {day(on)}</h1>
        <p className="range">
          Each date is when CartCheck expects you to run out, with the days it's likely to fall between. Still
          have some? Renew it and the date moves later.
        </p>
      </section>
      {items.length === 0 ? (
        <section className="card notice">
          <h1>Nothing runs out soon</h1>
          <p>Everything you buy should last past your shop after next.</p>
        </section>
      ) : (
        <ul className="card due">
          <li className="due-head" aria-hidden="true">
            <span>Item</span>
            <span>Date due</span>
          </li>
          {items.map((item) => (
            <Due
              key={`${item.item_id}-${item.run_out}`}
              item={item}
              before={earlier[item.item_id]}
              today={on}
              renew={renew}
            />
          ))}
        </ul>
      )}
      {left_out > 0 && (
        <p className="legend">
          {left_out === 1 ? "One staple" : `${left_out} staples`} left out: too few purchases across everyone to
          guess when they run out.
        </p>
      )}
    </>
  );
}

type DueProps = { item: NeedItem; before?: string; today: string; renew: (item: NeedItem) => Promise<void> };

function Due({ item, before, today, renew }: DueProps) {
  const [state, setState] = useState<"idle" | "renewing" | "failed">("idle");
  const [problem, setProblem] = useState("");
  const overdue = item.run_out < today;
  const onRenew = async () => {
    setState("renewing");
    try {
      await renew(item);
    } catch (error) {
      setProblem((error as ApiError).message);
      setState("failed");
    }
  };
  return (
    <li className="due-row">
      <span className="due-item">
        <span className="due-name">{item.name}</span>
        <span className="due-meta">
          buy {item.packs === 1 ? "1 pack" : `${item.packs} packs`} · likely {day(item.low)} to {day(item.high)}
        </span>
        {state === "failed" && (
          <span className="due-problem" role="alert">
            {problem}
          </span>
        )}
      </span>
      <span className="due-date">
        {before && <s className="stamp-old">{day(before)}</s>}
        <span className={overdue ? "stamp overdue" : "stamp"}>{overdue ? "Out now" : day(item.run_out)}</span>
      </span>
      <button className="button quiet" disabled={state === "renewing"} onClick={onRenew}>
        {state === "renewing" ? "Renewing" : "Still have some"}
      </button>
    </li>
  );
}
