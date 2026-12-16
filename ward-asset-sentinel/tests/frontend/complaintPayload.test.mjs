import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { buildComplaintFormData } from "../../frontend/src/complaintPayload.js";

const __dirname = dirname(fileURLToPath(import.meta.url));

test("buildComplaintFormData packages asset_id, text, optional photo, and valid GPS only", () => {
  const src = new FormData();
  src.set("asset_id", " SL-022 ");
  src.set("text", " Pole light flickering ");
  src.set("photo", new File([], "empty.jpg", { type: "image/jpeg" }));

  const noGps = buildComplaintFormData(src, null);
  assert.equal(noGps.get("asset_id"), "SL-022");
  assert.equal(noGps.get("text"), "Pole light flickering");
  assert.equal(noGps.get("photo"), null);
  assert.equal(noGps.get("lat"), null);
  assert.equal(noGps.get("lng"), null);

  // Invalid / sentinel (0, 0) coordinates must not be appended
  const badGps = buildComplaintFormData(src, { lat: 0, lng: 0 });
  assert.equal(badGps.get("lat"), null);
  assert.equal(badGps.get("lng"), null);

  // Valid photo + valid GPS preserved faithfully
  src.set("photo", new File([new Uint8Array([1, 2, 3])], "lamp.png", { type: "image/png" }));
  const full = buildComplaintFormData(src, { lat: 12.971234, lng: 77.591234 });
  assert.ok(full.get("photo") instanceof File);
  assert.equal(full.get("photo").size, 3);
  assert.equal(full.get("lat"), "12.971234");
  assert.equal(full.get("lng"), "77.591234");
});

test("Citizen Report form submits directly to complaints endpoint and avoids free-text agent/chat", () => {
  const publicJsx = readFileSync(resolve(__dirname, "../../frontend/src/public.jsx"), "utf8");
  const reportBlockStart = publicJsx.indexOf("export function Report(");
  const reportBlockEnd = publicJsx.indexOf("function hasValidCoords(");
  assert.ok(reportBlockStart !== -1 && reportBlockEnd > reportBlockStart);
  const reportSource = publicJsx.slice(reportBlockStart, reportBlockEnd);

  assert.match(reportSource, /buildComplaintFormData\(data,\s*where\)/);
  assert.match(reportSource, /run\(\s*"complaints"/);
  assert.match(reportSource, /window\.dispatchEvent\(new Event\("ward-refresh"\)\)/);
  assert.match(reportSource, /go\("track"\)/);
  assert.doesNotMatch(reportSource, /"agent\/chat"/);
  assert.doesNotMatch(reportSource, /File a complaint on/);
});
