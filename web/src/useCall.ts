// Loads one API answer for a view, and loads it again whenever `reload` changes.

import { useEffect, useState } from "react";
import { ApiError, call } from "./api";
import type { Link } from "./format";

export type Loaded<T> =
  | { state: "loading" }
  | { state: "done"; data: T }
  | { state: "failed"; error: ApiError };

export function useCall<T>(link: Link, path: string, reload = 0): Loaded<T> {
  const [loaded, setLoaded] = useState<Loaded<T>>({ state: "loading" });
  useEffect(() => {
    let current = true;
    setLoaded({ state: "loading" });
    call<T>(link, path)
      .then((data) => current && setLoaded({ state: "done", data }))
      .catch((error: ApiError) => current && setLoaded({ state: "failed", error }));
    return () => {
      current = false;
    };
  }, [link, path, reload]);
  return loaded;
}
