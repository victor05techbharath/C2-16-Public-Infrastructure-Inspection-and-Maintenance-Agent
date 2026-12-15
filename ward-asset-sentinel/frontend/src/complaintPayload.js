import { isValidCoordPair } from "./geo.js";

/**
 * Builds a multipart FormData payload for direct submission to POST /api/complaints.
 * Preserves optional photo uploads and exact GPS coordinates when valid.
 */
export function buildComplaintFormData(formData, coords = null) {
  const fd = new FormData();
  fd.set("asset_id", String(formData.get("asset_id") || "").trim());
  fd.set("text", String(formData.get("text") || "").trim());

  const file = formData.get("photo");
  if (file && typeof file === "object" && file.size > 0) {
    fd.set("photo", file);
  }
  if (coords && isValidCoordPair(coords.lat, coords.lng)) {
    fd.set("lat", String(coords.lat));
    fd.set("lng", String(coords.lng));
  }
  return fd;
}
