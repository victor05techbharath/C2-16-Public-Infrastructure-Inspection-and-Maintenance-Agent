"""Risk score and maintenance rules. Pure functions: no database, no network."""
import math
from datetime import date, timedelta

# type: (inspection interval in days, design life in years, team skill)
TYPES = {
    "Streetlight": (90, 10, "Electrical"), "Road segment": (120, 8, "Civil"), "Drain": (60, 25, "Civil"),
    "Water pump": (45, 12, "Mechanical"), "Public toilet": (15, 15, "Sanitation"),
    "CCTV camera": (60, 6, "Electrical"), "Park equipment": (60, 8, "Civil"), "Fire extinguisher": (30, 10, "Fire safety"),
}
# ordered from least to most serious
KINDS = ["Preventive inspection", "Complaint check", "Corrective repair", "Detailed inspection / replacement"]


def due_date(asset):
    return date.fromisoformat(asset["last_inspected"]) + timedelta(days=TYPES[asset["type"]][0])


def score(asset, failure_dates, complaint_dates, today):
    """complaint_dates are the dates of unresolved complaints."""
    failures = sum(d >= today - timedelta(days=183) for d in failure_dates)
    complaints = sum(d >= today - timedelta(days=90) for d in complaint_dates)
    life = TYPES[asset["type"]][1]
    age = max(0.0, (today - date.fromisoformat(asset["installed_on"])).days / 365.25)
    overdue = max(0, (today - due_date(asset)).days)
    factors = [
        (f"Inspection finding ({asset['condition']} of 5)", (5 - asset["condition"]) * 6, 24),
        (f"Failures in 6 months ({failures})", min(21, failures * 7), 21),
        (f"Open complaints in 90 days ({complaints})", min(15, complaints * 5), 15),
        (f"Criticality and usage ({asset['criticality']} of 5)", asset["criticality"] * 4, 20),
        (f"Age ({int(age)} of {life} years)", int(min(1, age / life) * 10 + 0.5), 10),
        ("Exposed location", 5 if asset["exposed"] else 0, 5),
        (f"Overdue inspection ({overdue} days)", min(5, math.ceil(overdue / 7)), 5),
    ]
    total = sum(f[1] for f in factors)
    band = "Critical" if total >= 70 else "High" if total >= 50 else "Medium" if total >= 35 else "Low"
    return {"score": total, "band": band, "recurring": failures >= 3, "failures": failures, "complaints": complaints,
            "factors": [{"label": a, "value": b, "max": c} for a, b, c in factors]}


def plan(asset, risk, complaint_dates, today):
    """Returns (kind, days, reason) or None."""
    if risk["recurring"]:
        return (KINDS[3], 3, f"High-risk recurring asset: {risk['failures']} failures in 6 months. "
                "Another patch repair is unlikely to hold. Inspect in detail and plan replacement.")
    if asset["condition"] <= 2 or risk["score"] >= 50:
        return (KINDS[2], 2 if risk["score"] >= 70 else 7,
                f"{risk['band']} risk ({risk['score']}), condition {asset['condition']} of 5.")
    if any(d >= today - timedelta(days=14) for d in complaint_dates):
        return (KINDS[1], 7, "A recent complaint needs a site check.")
    if due_date(asset) < today:
        return (KINDS[0], 7, f"Inspection was due on {due_date(asset).isoformat()}.")
    return None
