
export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

export async function api(method, path, body) {
  const init = { method, headers: {} };
  if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(path, init); }
  catch { throw new ApiError("Can't reach the RBH Code server. Is it still running?", 0); }
  let data = null;
  try { data = await res.json(); } catch {}
  if (!res.ok) throw new ApiError((data && data.error) || `Request failed (${res.status})`, res.status);
  return data;
}

export async function upload(file) {
  let res;
  try {
    res = await fetch("/api/attachments", { method: "POST", headers: { "X-Filename": encodeURIComponent(file.name || "pasted") }, body: file });
  } catch { throw new ApiError("Upload failed: the server can't be reached.", 0); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(data.error || "Upload failed", res.status);
  return data;
}
