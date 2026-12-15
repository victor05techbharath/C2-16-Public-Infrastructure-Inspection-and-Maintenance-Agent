export function buildRiskPolicyPatchPayload(rawThreshold, rawReason = "") {
  if (typeof rawThreshold === "boolean" || rawThreshold === null || rawThreshold === undefined) {
    throw new Error("Enter a whole complaint criticality threshold from 1 to 100.");
  }
  const text = String(rawThreshold).trim();
  if (!/^\d+$/.test(text)) {
    throw new Error("Enter a whole complaint criticality threshold from 1 to 100.");
  }
  const threshold = Number(text);
  if (!Number.isInteger(threshold) || threshold < 1 || threshold > 100) {
    throw new Error("Critical complaint threshold must be between 1 and 100.");
  }
  const reason = typeof rawReason === "string" ? rawReason.trim().slice(0, 300) : "";
  const payload = { complaint_criticality_threshold: threshold };
  if (reason) payload.reason = reason;
  return payload;
}

export function getCriticalComplaintCount(asset) {
  const val = asset?.risk?.critical_complaints;
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

export function getComplaintCriticalityMeta(complaint) {
  const crit = complaint?.complaint_criticality;
  if (!crit || typeof crit.score !== "number" || typeof crit.threshold !== "number") {
    return null;
  }
  return {
    score: crit.score,
    threshold: crit.threshold,
    isCritical: Boolean(crit.is_critical),
    components: crit.components || null,
  };
}

export function isPhotoCheckSupported(me) {
  if (!me || !me.ai) return false;
  if (typeof me.photo_check_supported === "boolean") {
    return me.photo_check_supported;
  }
  return me.storage_backend === "sqlite";
}
