// The page: who is asking (from their link), the three views, and how many receipts they have.

import { useMemo, useState } from "react";
import type { Status } from "./api";
import { AddView } from "./AddView";
import { readLink } from "./format";
import { NeedsView } from "./NeedsView";
import { PlanView } from "./PlanView";
import { useCall } from "./useCall";

const VIEWS = [
  { id: "plan", label: "This week" },
  { id: "needs", label: "Running low" },
  { id: "add", label: "Add receipts" },
] as const;
type View = (typeof VIEWS)[number]["id"];

export function App() {
  const link = useMemo(() => readLink(window.location.hash), []);
  if (!link) {
    return (
      <main className="page">
        <section className="card notice">
          <h1>Open your own link</h1>
          <p>
            CartCheck shows each person only their own groceries, so it needs the link that was sent to
            you. It looks like <code>http://…/#person=your-name&amp;key=…</code>.
          </p>
        </section>
      </main>
    );
  }
  return <Signed link={link} />;
}

function Signed({ link }: { link: NonNullable<ReturnType<typeof readLink>> }) {
  const [view, setView] = useState<View>("plan");
  const [saved, setSaved] = useState(0); // bumps after each saved receipt, so every view reloads
  const status = useCall<Status>(link, "status", saved);
  const needed = status.state === "done" ? status.data.receipts_needed : 0;

  return (
    <>
      <header className="bar">
        <div className="bar-row">
          <span className="wordmark">CartCheck</span>
          <span className="who">
            {link.person}
            {status.state === "done" && <span className="count"> · {status.data.receipts} receipts</span>}
          </span>
        </div>
        <nav className="tabs" role="tablist" aria-label="Views">
          {VIEWS.map((v) => (
            <button
              key={v.id}
              role="tab"
              id={`tab-${v.id}`}
              aria-selected={view === v.id}
              aria-controls={`view-${v.id}`}
              className="tab"
              onClick={() => setView(v.id)}
            >
              {v.label}
            </button>
          ))}
        </nav>
      </header>
      <main className="page" id={`view-${view}`} role="tabpanel" aria-labelledby={`tab-${view}`}>
        {view === "plan" && <PlanView link={link} reload={saved} needed={needed} onAdd={() => setView("add")} />}
        {view === "needs" && <NeedsView link={link} reload={saved} needed={needed} onAdd={() => setView("add")} />}
        {view === "add" && <AddView link={link} onSaved={() => setSaved((n) => n + 1)} />}
      </main>
    </>
  );
}
