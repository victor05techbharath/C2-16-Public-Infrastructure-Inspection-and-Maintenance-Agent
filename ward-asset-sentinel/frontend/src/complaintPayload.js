import { isValidCoordPair } from "./geo.js";

/**
 * Builds a multipart FormData payload for direct submission to POST /api/complaints.
 * Preserves optional photo uploads and exact GPS coordinates when valid.
 */
export function buildComplaintFormData(formData, coords = null) {
  const fd = new FormData();
  const rawAid = String(formData.get("asset_id") || "").trim();
  fd.set("asset_id", rawAid === "__UNMATCHED__" ? "" : rawAid);
  fd.set("text", String(formData.get("text") || "").trim());

  const reportedAddress = String(formData.get("reported_address") || "").trim();
  if (reportedAddress) {
    fd.set("reported_address", reportedAddress);
  }
  const issueCategory = String(formData.get("issue_category") || "").trim();
  if (issueCategory) {
    fd.set("issue_category", issueCategory);
  }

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
