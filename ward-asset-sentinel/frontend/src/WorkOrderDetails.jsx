import React, { useEffect, useState } from "react";
import { api, useData } from "./api";
import { Field, Form, Loading, Photo, Pill, formatOrderId, useAction } from "./common";
import { isPhotoCheckSupported } from "./policyContract";

const LIFECYCLE_STAGES = [
  { key: "created", label: "1. Created" },
  { key: "assigned", label: "2. Assigned" },
  { key: "in_progress", label: "3. In Progress" },
  { key: "evidence", label: "4. Evidence" },
  { key: "review", label: "5. Officer Review" },
  { key: "decision", label: "6. Decision" },
  { key: "resolved", label: "7. Resolved" },
  { key: "audit", label: "8. Audit Trail" },
];

function computeStageStates(d) {
  if (!d) return LIFECYCLE_STAGES.map((st) => ({ ...st, state: "pending", dot: "·" }));
  const isClosed = d.status === "closed";
  const isReview = d.status === "review";
  const hasTeam = Boolean(d.team || d.assignee_id);
  const hasProgress = Boolean((d.progress_updates && d.progress_updates.length > 0) || d.progress_count > 0);
  const hasEvidence = Boolean(d.completion_evidence || d.photo);
  const rejCount = d.rejection_history?.length || d.rejection_count || 0;
  const hasRejection = rejCount > 0;
  const isInRework = hasRejection && !isClosed && !isReview;
  const hasAudit = Boolean(d.timeline && d.timeline.length > 0);

  const states = {
    created: "done",
    assigned: (hasTeam || hasProgress || hasEvidence || isReview || isClosed) ? "done" : "active",
    in_progress: isClosed || isReview || hasEvidence
      ? (isInRework && !hasEvidence ? "rework" : "done")
      : (hasProgress || d.status === "in_progress")
        ? (isInRework ? "rework" : "active")
        : (hasTeam ? "active" : "pending"),
    evidence: (isReview || isClosed || hasEvidence)
      ? "done"
      : (isInRework ? "rejected" : (hasProgress || d.status === "in_progress" ? "active" : "pending")),
    review: isClosed
      ? "done"
      : isReview
        ? "active"
        : (isInRework ? "rejected" : "pending"),
    decision: isClosed
      ? "done"
      : isReview
        ? "active"
        : (hasRejection ? "rejected" : "pending"),
    resolved: isClosed ? "done" : "pending",
    audit: isClosed ? "done" : (hasAudit ? "active" : "pending"),
  };
  const dotFor = (state, idx) => {
    if (state === "done") return "✓";
    if (state === "rejected") return "!";
    if (state === "rework") return "↻";
    return idx + 1;
  };
  return LIFECYCLE_STAGES.map((st, idx) => {
    let label = st.label;
    if (st.key === "in_progress" && isInRework) label = `3. Rework (#${rejCount})`;
    if (st.key === "decision" && hasRejection && !isClosed) label = `6. Rejected (×${rejCount})`;
    return { ...st, label, state: states[st.key], dot: dotFor(states[st.key], idx) };
  });
}

export function WorkOrderDetailsModal({
  orderId,
  user,
  ai = false,
  storageBackend = "sqlite",
  photoCheckSupported = null,
  onClose,
  onUpdated,
}) {
  const state = useData(orderId ? `orders/${orderId}` : null);
  const [busy, run] = useAction();
  const [progressNote, setProgressNote] = useState("");
  const role = user?.role || "public";
  const isStaff = role === "employee" || role === "admin" || role === "super_admin";
  const isAdmin = role === "admin" || role === "super_admin";
  const isTech = role === "technician";
  const canCheckPhoto = typeof photoCheckSupported === "boolean"
    ? Boolean(ai && photoCheckSupported)
    : isPhotoCheckSupported({ ai, storage_backend: storageBackend });

  useEffect(() => {
    setProgressNote("");
  }, [orderId]);

  if (!orderId) return null;

  const refreshAll = () => {
    state.reload();
    onUpdated?.();
    window.dispatchEvent(new Event("ward-refresh"));
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="panel modal-card modal-wide stack" onClick={(e) => e.stopPropagation()} role="dialog" aria-label={`Work Order ${formatOrderId(orderId)}`}>
        <div className="row between">
          <div>
            <h2>{formatOrderId(orderId)} · Consolidated Work Order Lifecycle</h2>
            <p className="muted" style={{ fontSize: 12 }}>
              Single workspace for creation, assignment, progress, evidence, review, resolution, and audit history.
            </p>
          </div>
          <button type="button" className="btn-sm" onClick={onClose}>Close</button>
        </div>

        <Loading state={state}>{(d) => {
          const stages = computeStageStates(d);
          const rejCount = d.rejection_history?.length || d.rejection_count || 0;
          const statusLabel = d.status === "closed" ? "Resolved" : d.status === "review" ? "Officer Review" : d.status === "in_progress" ? "In Progress" : d.status;
          const canUpdateProgress = (isTech || isStaff) && (d.status === "assigned" || d.status === "in_progress");
          const canSubmitEvidence = isTech && (d.status === "assigned" || d.status === "in_progress");
          const canVerify = isStaff && d.status === "review";
          const canAssign = isAdmin && (d.status === "queued" || d.status === "assigned" || d.status === "in_progress");

          return (
            <div className="stack" style={{ gap: 14 }}>
              <div className="wo-stepper" aria-label="Work order lifecycle stages">
                {stages.map((st) => (
                  <div
                    key={st.key}
                    className={`wo-step ${st.state}`}
                  >
                    <span className="wo-step-dot">{st.dot}</span>
                    <span>{st.label}</span>
                  </div>
                ))}
              </div>
              {rejCount > 0 && (
                <div className={`wo-rework-banner ${d.status === "closed" ? "resolved" : "active"}`}>
                  {d.status === "closed"
                    ? `Rework History: Returned ${rejCount}× during review, resubmitted with updated evidence, and verified closed.`
                    : d.status === "review"
                      ? `Resubmitted for Officer Review after ${rejCount} prior rejection(s). Compare prior evidence below before deciding.`
                      : `Rework Loop Active (×${rejCount} rejected): Returned to ${d.team || "technician"} with rejected evidence preserved below. Log rework progress & resubmit proof.`}
                </div>
              )}

              <div className="grid-2">
                <div className="panel stack" style={{ background: "rgba(255,255,255,0.02)" }}>
                  <div className="row between">
                    <b>{d.asset_id} · {d.asset_name}</b>
                    <Pill tone={d.status === "closed" ? "Resolved" : d.status === "review" ? "InProgress" : d.risk?.band || "Pending"}>
                      {statusLabel}
                    </Pill>
                  </div>
                  <div className="muted" style={{ fontSize: 13 }}>{d.place} · {d.asset_type || d.type}</div>
                  <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                    <Pill tone={d.priority || d.risk?.band || "Medium"}>{d.priority || d.risk?.band || "Medium"} Priority</Pill>
                    {d.escalated ? <Pill tone="Critical">Escalated</Pill> : null}
                    {d.safety_hazard ? <Pill tone="Critical">Safety Hazard</Pill> : null}
                    <Pill tone="Info">{d.kind}</Pill>
                  </div>
                  <p><b>Reason:</b> {d.reason}</p>
                  <div className="row between muted" style={{ fontSize: 12 }}>
                    <span>Created: {d.created_on || "—"} ({d.source || "rules"})</span>
                    <span>Due: {d.due_on || "—"}</span>
                    <span>Closed: {d.closed_on || "—"}</span>
                  </div>
                  <div className="row between muted" style={{ fontSize: 12 }}>
                    <span>Assigned Team: <b>{d.team || "Unassigned"}</b></span>
                    <span>Risk at creation: {d.risk_score_at_creation ?? d.risk?.score ?? 0}/100</span>
                  </div>
                  {d.complaints?.length > 0 && (
                    <div>
                      <b style={{ fontSize: 13 }}>Linked Complaints</b>
                      <ul className="clean" style={{ marginTop: 4 }}>
                        {d.complaints.map((c, idx) => <li key={idx} style={{ fontSize: 13 }}>{c}</li>)}
                      </ul>
                    </div>
                  )}
                </div>

                <div className="panel stack" style={{ background: "rgba(255,255,255,0.02)" }}>
                  <h3>Role Actions &amp; Evidence</h3>

                  {canAssign && (d.available_teams?.length > 0) && (
                    <Field label="Assign / Reassign Maintenance Team">
                      <select
                        aria-label={`Assign team for ${formatOrderId(d.id)}`}
                        value={d.team || ""}
                        disabled={busy}
                        onChange={(e) => run(`orders/${d.id}/assign`, { team: e.target.value }, "Team assigned.", refreshAll)}
                      >
                        <option value="" disabled>Choose team</option>
                        {d.available_teams.map((t) => (
                          <option key={t.name} value={t.name}>{t.name} ({t.load}/{t.capacity})</option>
                        ))}
                      </select>
                    </Field>
                  )}

                  {canUpdateProgress && (
                    <div className="stack" style={{ paddingTop: 6, borderTop: "1px solid var(--line)" }}>
                      <Field label="Log In-Progress Execution Note">
                        <div className="row" style={{ gap: 8 }}>
                          <input
                            value={progressNote}
                            onChange={(e) => setProgressNote(e.target.value)}
                            placeholder="e.g. Isolated circuit, awaiting replacement ballast..."
                            disabled={busy}
                          />
                          <button
                            type="button"
                            className="btn-sm primary"
                            disabled={busy || !progressNote.trim()}
                            onClick={() =>
                              run(`orders/${d.id}/progress`, { note: progressNote.trim() }, "Progress note logged.", () => {
                                setProgressNote("");
                                refreshAll();
                              })
                            }
                          >
                            Log Progress
                          </button>
                        </div>
                      </Field>
                    </div>
                  )}

                  {canSubmitEvidence && (
                    <Form
                      onSubmit={(fd, form) =>
                        run(`orders/${d.id}/submit`, fd, "Sent for verification.", () => {
                          form.reset();
                          refreshAll();
                        })
                      }
                    >
                      <Field label="What did you do"><textarea name="note" rows="2" required placeholder="Describe repair or inspection work..." /></Field>
                      <Field label="Photo proof (required)"><input type="file" name="photo" accept="image/*" capture="environment" required /></Field>
                      <button className="primary" disabled={busy}>Mark work done</button>
                    </Form>
                  )}

                  {d.completion_evidence && (
                    <div className="stack">
                      <div><b>Completion Note:</b> {d.completion_evidence.notes || d.note || "—"}</div>
                      <Photo name={d.completion_evidence.photo || d.photo} label={`Proof for ${formatOrderId(d.id)}`} />
                      {d.ai_check && <div className="advice">AI photo check: {d.ai_check}</div>}
                      {canVerify && canCheckPhoto && (d.completion_evidence.photo || d.photo) && (
                        <button type="button" disabled={busy} onClick={() => run(`orders/${d.id}/check-photo`, {}, "AI photo check finished.", refreshAll)}>
                          Ask AI to check photo
                        </button>
                      )}
                    </div>
                  )}

                  {canVerify && (
                    <Form
                      onSubmit={(fd, form) => {
                        const approved = form.dataset.choice === "approve";
                        run(
                          `orders/${d.id}/verify`,
                          { approved, replaced: fd.has("replaced"), comment: fd.get("comment") },
                          approved ? "Verified and closed." : "Returned for correction.",
                          refreshAll,
                        );
                      }}
                    >
                      <input name="comment" placeholder="Verification or return comment (optional)" aria-label="Comment" />
                      <label className="row"><input type="checkbox" name="replaced" /> The asset was replaced with a new one</label>
                      <div className="row" style={{ gap: 8 }}>
                        <button className="primary" disabled={busy} onClick={(e) => (e.currentTarget.form.dataset.choice = "approve")}>
                          Verify and close
                        </button>
                        <button disabled={busy} onClick={(e) => (e.currentTarget.form.dataset.choice = "reject")}>
                          Send back
                        </button>
                      </div>
                    </Form>
                  )}

                  {d.verification?.decision && (
                    <div className="advice">
                      <b>Verification Decision:</b> {d.verification.decision}
                      {d.verification.verified_at ? ` on ${d.verification.verified_at}` : ""}
                      {d.verification.comment ? ` — "${d.verification.comment}"` : ""}
                    </div>
                  )}

                  {d.rejection_history?.length > 0 && (
                    <div className="stack">
                      <b style={{ fontSize: 13, color: "#fca5a5" }}>Returned for Correction &amp; Rejected Evidence ({d.rejection_history.length})</b>
                      <ul className="clean">
                        {d.rejection_history.map((r, i) => (
                          <li key={i} style={{ fontSize: 12 }} className="stack">
                            <div>{r.rejected_at} ({r.rejected_by}): {r.comment || "Sent back for rework"}</div>
                            {r.prior_evidence && (
                              <div className="muted" style={{ paddingLeft: 8, borderLeft: "2px solid rgba(248, 113, 113, 0.45)" }}>
                                <span>Preserved rejected note: {r.prior_evidence.notes || "—"}</span>
                                {r.prior_evidence.photo && (
                                  <div style={{ marginTop: 4 }}>
                                    <Photo name={r.prior_evidence.photo} label={`Rejected proof #${i + 1}`} />
                                  </div>
                                )}
                              </div>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              </div>

              <div className="grid-2">
                <div className="panel stack" style={{ background: "rgba(255,255,255,0.02)", maxHeight: 220, overflowY: "auto" }}>
                  <h3>Progress Updates ({d.progress_updates?.length || 0})</h3>
                  {!d.progress_updates?.length ? (
                    <p className="muted" style={{ fontSize: 12 }}>No interim progress notes recorded yet.</p>
                  ) : (
                    <ul className="clean">
                      {d.progress_updates.map((p, idx) => (
                        <li key={idx} style={{ fontSize: 12 }}>
                          <span className="muted">{p.at} · {p.by_name || p.by}</span><br />
                          {p.note}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="panel stack" style={{ background: "rgba(255,255,255,0.02)", maxHeight: 220, overflowY: "auto" }}>
                  <h3>Complete Audit &amp; Lifecycle Timeline</h3>
                  {!d.timeline?.length ? (
                    <p className="muted" style={{ fontSize: 12 }}>No lifecycle events recorded yet.</p>
                  ) : (
                    <ul className="clean wo-timeline">
                      {d.timeline.map((ev, idx) => (
                        <li key={idx} style={{ fontSize: 12 }}>
                          <span className="muted">{ev.at} · {ev.kind} · {ev.actor}</span><br />
                          {ev.summary}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </div>
          );
        }}</Loading>
      </div>
    </div>
  );
}
