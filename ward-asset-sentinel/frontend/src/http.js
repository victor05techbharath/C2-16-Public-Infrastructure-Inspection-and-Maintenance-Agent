const ALLOWED_METHODS = new Set(["GET", "POST", "PATCH", "PUT", "DELETE"]);

export function buildApiRequestOptions(body, method) {
  const options = { headers: { "X-Ward": "1" } };
  let resolvedMethod = method ? String(method).trim().toUpperCase() : undefined;
  if (resolvedMethod) {
    if (!ALLOWED_METHODS.has(resolvedMethod)) {
      throw new Error(`Unsupported HTTP method: ${resolvedMethod}`);
    }
    options.method = resolvedMethod;
  } else if (body !== undefined) {
    options.method = "POST";
  }

  if (body !== undefined && options.method !== "GET") {
    if (typeof FormData !== "undefined" && body instanceof FormData) {
      options.body = body;
    } else {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
  }
  return options;
}

export async function requestApi(fetchImpl, path, body, method) {
  const options = buildApiRequestOptions(body, method);
  const res = await fetchImpl("/api/" + path, options).catch(() => {
    throw new Error("Cannot reach the server.");
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}
