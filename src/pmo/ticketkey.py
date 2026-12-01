"""Ticket comparison shared with MyPMO's dispatch."""

def same_ticket(old: object, new: object) -> bool:
    if not old or not new:
        return False
    def key(value: object) -> str:
        text = str(value or "").strip()
        if "#" in text:
            repo, number = text.rsplit("#", 1)
            text = repo.rsplit("/", 1)[-1] + "#" + number
        return text.lower()
    return key(old) == key(new)
