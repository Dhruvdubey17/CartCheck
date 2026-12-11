// This week's plan: which stores, what to buy at each, and what it costs, with every price's source.

import { useEffect, useState } from "react";
import type { Plan, PlanLine, Stop } from "./api";
import { day, dollars, freshness, type Link, seen } from "./format";
import { Missing, Problem, Rows } from "./states";
import { useCall } from "./useCall";

type Props = { link: Link; reload: number; needed: number; onAdd: () => void };

export function PlanView({ link, reload, needed, onAdd }: Props) {
  const [maxStops, setMaxStops] = useState(2);
  const plan = useCall<Plan>(link, `plan?max_stops=${maxStops}`, reload);
  if (needed > 0) {
    return <Missing needed={needed} onAdd={onAdd} />;
  }
  if (plan.state === "loading") {
    return <Rows label="Working out this week's plan" />;
  }
  if (plan.state === "failed" && plan.error.message.startsWith("With at most")) {
    // The server's sentence ends with the command line's --max-stops hint, which a page can't use.
    return (
      <section className="card notice problem" role="alert">
        <h1>Can't cover the whole list</h1>
        <p>{plan.error.message.replace(/ Try --max-stops \d+\.$/, "")}</p>
        <MoreStops max={maxStops} onMore={setMaxStops} />
      </section>
    );
  }
  if (plan.state === "failed") {
    return <Problem error={plan.error} onAdd={onAdd} />;
  }
  return <Week plan={plan.data} stale={plan.stale} person={link.person} onMore={setMaxStops} />;
}

function MoreStops({ max, onMore }: { max: number; onMore: (stops: number) => void }) {
  return (
    <button className="button quiet" onClick={() => onMore(max + 1)}>
      Allow {max + 1} stops
    </button>
  );
}

type WeekProps = { plan: Plan; stale: boolean; person: string; onMore: (stops: number) => void };

function Week({ plan, stale, person, onMore }: WeekProps) {
  const [bought, toggle] = useBought(person, plan.on);
  if (plan.stops.length === 0) {
    return (
      <section className="card notice">
        <h1>Nothing to buy this week</h1>
        <p>Every staple you buy should last past your shop after next. Check back after your next receipt.</p>
      </section>
    );
  }
  const stops = plan.stops.length === 1 ? "1 stop" : `${plan.stops.length} stops`;
  return (
    <>
      <section className="summary" aria-busy={stale}>
        <h1>
          Week of {day(plan.on)}: {stops}, about <span className="money">{dollars(plan.total_cents)}</span>
        </h1>
        <p className="range">
          Likely between <span className="money">{dollars(plan.low_cents)}</span> and{" "}
          <span className="money">{dollars(plan.high_cents)}</span>
          {plan.single_store && (
            <>
              . One store for everything would be {plan.single_store.chain} ({plan.single_store.branch}), about{" "}
              <span className="money">{dollars(plan.single_store.total_cents)}</span>
            </>
          )}
          .
        </p>
        {plan.one_more_stop_saves_cents !== null && plan.one_more_stop_saves_cents > 0 && (
          <p className="range">
            A stop past your limit of {plan.max_stops} would save{" "}
            <span className="money">{dollars(plan.one_more_stop_saves_cents)}</span> more.
          </p>
        )}
        {plan.one_more_stop_saves_cents !== null && plan.one_more_stop_saves_cents > 0 && (
          <MoreStops max={plan.max_stops} onMore={onMore} />
        )}
      </section>
      <ol className="stops">
        {plan.stops.map((stop, index) => (
          <StopCard
            key={`${stop.chain}-${stop.branch}-${stop.delivered_by}`}
            stop={stop}
            number={index + 1}
            openAtFirst={index === 0}
            bought={bought}
            toggle={toggle}
          />
        ))}
      </ol>
      <ul className="legend" aria-label="How each price was found">
        <li>
          <Mark kind="here" /> seen at this store
        </li>
        <li>
          <Mark kind="chain" /> seen at another branch
        </li>
        <li>
          <Mark kind="estimate" /> estimated from other stores or the U.S. average
        </li>
      </ul>
    </>
  );
}

type StopProps = {
  stop: Stop;
  number: number;
  openAtFirst: boolean;
  bought: Set<string>;
  toggle: (itemId: string) => void;
};

function StopCard({ stop, number, openAtFirst, bought, toggle }: StopProps) {
  const [open, setOpen] = useState(openAtFirst);
  const left = stop.lines.filter((line) => !bought.has(line.item_id)).length;
  const how = stop.delivered_by ? `delivered by ${stop.delivered_by}` : "in person";
  return (
    <li className={open ? "card stop open" : "card stop"}>
      <button className="stop-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="stop-number" aria-hidden="true">
          {number}
        </span>
        <span className="stop-name">
          {stop.chain} <span className="branch">{stop.branch}</span>
          <span className="how">
            {how} · {left === 0 ? "all bought" : `${left} of ${stop.lines.length} left`}
          </span>
        </span>
        <span className="money stop-total">{dollars(stop.subtotal_cents + stop.fee_cents)}</span>
      </button>
      {open && (
        <ul className="lines">
          {stop.lines.map((line) => (
            <Line key={line.item_id} line={line} done={bought.has(line.item_id)} toggle={toggle} />
          ))}
          {stop.fee_cents > 0 && (
            <li className="line fee">
              <span>Delivery fee</span>
              <span className="money">{dollars(stop.fee_cents)}</span>
            </li>
          )}
        </ul>
      )}
    </li>
  );
}

function Line({ line, done, toggle }: { line: PlanLine; done: boolean; toggle: (id: string) => void }) {
  return (
    <li className={done ? "line done" : "line"}>
      <label className="line-check">
        <input type="checkbox" checked={done} onChange={() => toggle(line.item_id)} />
        <span className="line-name">{line.name}</span>
      </label>
      <span className="money line-price">{dollars(line.cents)}</span>
      <span className="line-source">
        <Mark kind={freshness(line.source)} />
        <span>
          {seen(line.source, line.days_old)} · <span className="money">{dollars(line.low_cents)}</span> to{" "}
          <span className="money">{dollars(line.high_cents)}</span>
        </span>
      </span>
    </li>
  );
}

// How directly a price was seen, drawn as a line: solid, dashed, or a short tick.
function Mark({ kind }: { kind: ReturnType<typeof freshness> }) {
  return <span className={`mark mark-${kind}`} aria-hidden="true" />;
}

// What's already in the basket this week stays ticked on this device.
function useBought(person: string, week: string): [Set<string>, (itemId: string) => void] {
  const storageKey = `cartcheck:bought:${person}:${week}`;
  const [bought, setBought] = useState<Set<string>>(
    () => new Set(JSON.parse(localStorage.getItem(storageKey) ?? "[]")),
  );
  useEffect(() => {
    localStorage.setItem(storageKey, JSON.stringify([...bought]));
  }, [storageKey, bought]);
  const toggle = (itemId: string) => {
    const next = new Set(bought);
    if (next.has(itemId)) {
      next.delete(itemId);
    } else {
      next.add(itemId);
    }
    setBought(next);
  };
  return [bought, toggle];
}
