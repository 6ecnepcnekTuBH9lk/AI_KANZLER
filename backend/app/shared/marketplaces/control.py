from datetime import UTC, datetime


def control_budget(options, seconds):
    """Bound user-initiated verification requests so tomorrow's slot remains free."""
    if options.get("trigger") == "control" and options.get("control_deadline"):
        end = datetime.fromisoformat(options["control_deadline"])
        return min(seconds, max(0, (end - datetime.now(UTC)).total_seconds()))
    return seconds
