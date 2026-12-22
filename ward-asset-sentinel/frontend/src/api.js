import { useCallback, useEffect, useState } from "react";
import { requestApi } from "./http";

export async function api(path, body, method) {
  return requestApi(fetch, path, body, method);
}

/** Loads a resource and refreshes it periodically so roles see each other's changes. */
export function useData(path, pollMs = 8000) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const reload = useCallback(
    () => {
      if (!path) return Promise.resolve(null);
      return api(path).then((d) => { setData(d); setError(""); }).catch((e) => setError(e.message));
    },
    [path],
  );
  useEffect(() => {
    setData(null);
    setError("");
    if (!path) return undefined;
    reload();
    const timer = setInterval(reload, pollMs);
    window.addEventListener("ward-refresh", reload);
    return () => {
      clearInterval(timer);
      window.removeEventListener("ward-refresh", reload);
    };
  }, [path, reload, pollMs]);
  return { data, error, reload };
}
