"""Order status order (M2). The simulator will call next_status."""
STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def next_status(current: str) -> str:
    i = STATUSES.index(current)  # ValueError for an unknown status
    return STATUSES[min(i + 1, len(STATUSES) - 1)]
