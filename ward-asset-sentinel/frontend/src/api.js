import { useCallback, useEffect, useState } from "react";

export async function api(path, body, method) {
  const options = { headers: { "X-Ward": "1" } };
  if (body !== undefined) {
    options.method = method || "POST";
    if (body instanceof FormData) options.body = body;
    else {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
  } else if (method) {
    options.method = method;
  }
  const res = await fetch("/api/" + path, options).catch(() => {
    throw new Error("Cannot reach the server.");
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

/** Loads a resource and refreshes it every 8 seconds so roles see each other's changes. */
export function useData(path) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const reload = useCallback(
    () => api(path).then((d) => { setData(d); setError(""); }).catch((e) => setError(e.message)),
    [path],
  );
  useEffect(() => {
    setData(null);
    reload();
    const timer = setInterval(reload, 8000);
    window.addEventListener("ward-refresh", reload);
    return () => {
      clearInterval(timer);
      window.removeEventListener("ward-refresh", reload);
    };
  }, [reload]);
  return { data, error, reload };
}
