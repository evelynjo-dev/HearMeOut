"""Aggregate private workspace analytics without exposing individual reports."""

import csv
import io
from collections import Counter
from datetime import datetime, timedelta, timezone

VALID_DAYS = {"all": None, "7": 7, "30": 30, "90": 90}
VALID_TYPES = {"all", "common", "department"}
STATUS_LABELS = ("Submitted", "Under Review", "Action Taken", "Resolved", "Withdrawn")
PRIORITY_LABELS = ("Low", "Medium", "High", "Urgent")


def timestamp(value):
    """Handle both timezone-aware ISO timestamps and older SQLite UTC timestamps."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def build_insights(tickets, days, complaint_type, as_of):
    cutoff = as_of - timedelta(days=VALID_DAYS[days]) if days != "all" else None
    selected = []
    for ticket in tickets:
        if complaint_type != "all" and ticket["type"] != complaint_type:
            continue
        created = timestamp(ticket["created_at"])
        if cutoff and (created is None or created < cutoff or created > as_of):
            continue
        selected.append(ticket)

    active = [t for t in selected if not t["withdrawn"] and t["status"] != "Resolved"]
    resolved = [t for t in selected if not t["withdrawn"] and t["status"] == "Resolved"]
    eligible = [t for t in selected if not t["withdrawn"]]
    ratings = [t["feedback"]["rating"] for t in resolved if t.get("feedback")]
    durations = []
    for ticket in resolved:
        created = timestamp(ticket["created_at"])
        transitions = [timestamp(e.get("at")) for e in ticket.get("history", []) if e.get("kind") == "status"]
        transitions = [t for t in transitions if t is not None]
        if created and transitions and created <= max(transitions) <= as_of:
            durations.append((max(transitions) - created).total_seconds() / 3600)

    statuses = Counter("Withdrawn" if t["withdrawn"] else t["status"] for t in selected)
    priorities = Counter(t["priority"] for t in selected)
    categories = Counter(t["category"] for t in selected)
    months = Counter()
    for ticket in selected:
        created = timestamp(ticket["created_at"])
        if created:
            months[created.astimezone(timezone.utc).strftime("%Y-%m")] += 1

    def breakdown(counts, labels):
        return [{"label": label, "count": counts[label]} for label in labels]

    return {
        "filters": {"days": days, "type": complaint_type},
        "as_of": as_of.isoformat(),
        "metrics": {
            "total": len(selected),
            "open": len(active),
            "resolved": len(resolved),
            "withdrawn": len(selected) - len(eligible),
            "urgent_open": sum(t["priority"] == "Urgent" for t in active),
            "escalated": sum(t["escalated"] for t in selected),
            "overdue_awaiting_review": sum(
                t["status"] == "Submitted" and (due := timestamp(t["dueAt"])) is not None and due <= as_of
                for t in active
            ),
            "resolution_rate": round(100 * len(resolved) / len(eligible), 1) if eligible else None,
            "average_resolution_hours": round(sum(durations) / len(durations), 1) if durations else None,
            "resolution_time_sample": len(durations),
            "average_feedback": round(sum(ratings) / len(ratings), 1) if ratings else None,
        },
        "by_status": breakdown(statuses, STATUS_LABELS),
        "by_priority": breakdown(priorities, PRIORITY_LABELS),
        "by_category": breakdown(categories, sorted(categories, key=lambda c: (-categories[c], c))),
        "by_month": breakdown(months, sorted(months)),
    }


def insights_csv(report):
    """Export aggregates only: no references, titles, identity, messages or evidence."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["section", "label", "value"])
    for key, value in report["filters"].items():
        writer.writerow(["filter", key, value])
    writer.writerow(["filter", "as_of_utc", report["as_of"]])
    for key, value in report["metrics"].items():
        writer.writerow(["metric", key, "" if value is None else value])
    for group in ("by_status", "by_priority", "by_category", "by_month"):
        for row in report[group]:
            writer.writerow([group, row["label"], row["count"]])
    return output.getvalue()
