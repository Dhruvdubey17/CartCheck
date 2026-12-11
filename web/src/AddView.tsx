// Upload receipt photos one at a time and show what was read, or why a receipt wasn't saved.

import { useState } from "react";
import { ApiError, call, type ReceiptResult } from "./api";
import { day, dollars, type Link } from "./format";

const TYPES = ["image/jpeg", "image/png", "image/heic"];

type Upload = { id: number; name: string; result: ReceiptResult | "waiting" | "reading" | ApiError };

export function AddView({ link, onSaved }: { link: Link; onSaved: () => void }) {
  const [uploads, setUploads] = useState<Upload[]>([]);
  const busy = uploads.some((u) => u.result === "waiting" || u.result === "reading");

  const send = async (files: File[]) => {
    const batch = files.map((file, index) => ({ id: Date.now() + index, name: file.name, result: "waiting" as const }));
    setUploads((now) => [...batch, ...now]);
    // One at a time: the Mac reads one receipt at a time anyway.
    for (const [index, file] of files.entries()) {
      const id = batch[index].id;
      const update = (result: Upload["result"]) =>
        setUploads((now) => now.map((u) => (u.id === id ? { ...u, result } : u)));
      update("reading");
      try {
        const result = await call<ReceiptResult>(link, "receipts", {
          method: "POST",
          headers: { "Content-Type": TYPES.includes(file.type) ? file.type : "image/jpeg" },
          body: file,
        });
        update(result);
        if (result.saved) {
          onSaved();
        }
      } catch (error) {
        update(error as ApiError);
      }
    }
  };

  return (
    <>
      <section className="summary">
        <h1>Add receipts</h1>
        <p className="range">
          Take a photo of the whole receipt, flat and in focus. Each one takes about a minute to read, and the
          other views wait while it does. A receipt whose lines don't add up to its total isn't saved, and you'll
          see why.
        </p>
      </section>
      <label className="button primary upload">
        Choose receipt photos
        <input
          type="file"
          accept={TYPES.join(",")}
          multiple
          disabled={busy}
          className="visually-hidden"
          onChange={(event) => {
            const files = [...(event.target.files ?? [])];
            event.target.value = "";
            if (files.length > 0) {
              send(files);
            }
          }}
        />
      </label>
      {uploads.length > 0 && (
        <ul className="uploads" aria-live="polite">
          {uploads.map((upload) => (
            <UploadRow key={upload.id} upload={upload} />
          ))}
        </ul>
      )}
    </>
  );
}

function UploadRow({ upload }: { upload: Upload }) {
  const { name, result } = upload;
  if (result === "waiting" || result === "reading") {
    return (
      <li className="card upload-row">
        <span className="upload-name">{name}</span>
        <span className="upload-state">{result === "waiting" ? "Waiting" : "Reading, about a minute"}</span>
        {result === "reading" && <span className="progress" aria-hidden="true" />}
      </li>
    );
  }
  if (result instanceof ApiError || !result.saved) {
    const message = result instanceof ApiError ? result.message : result.error;
    return (
      <li className="card upload-row problem">
        <span className="upload-name">{name}</span>
        <span className="upload-state">Not saved</span>
        <pre className="gap">{message}</pre>
      </li>
    );
  }
  const staples = result.lines.filter((line) => line.item_id !== "other").length;
  return (
    <li className="card upload-row saved">
      <span className="upload-name">{name}</span>
      <span className="upload-state">
        Saved: {result.chain} ({result.branch}), {day(result.bought_on)},{" "}
        <span className="money">{dollars(result.total_cents)}</span>, {result.lines.length} lines, {staples} staples
      </span>
      {result.note && <span className="upload-note">{result.note}</span>}
    </li>
  );
}
