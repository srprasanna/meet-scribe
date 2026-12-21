"""Identity keys that decide when two calendar events are the same meeting.

Pure functions: no network, no logging. Keys are plain text built from the iCalUID or the
normalised join URL, so never log them. The start time is part of a meeting's identity in
storage, not in these keys.
"""

from scribe.providers._common.join_links import join_key


def dedupe_key(ical_uid: str | None, join_url: str | None, account_id: str, event_id: str) -> str:
    """Same iCalUID, else same normalised join URL, else distinct per account and event."""
    uid = ical_uid if ical_uid and ical_uid.strip() else None
    url = join_url if join_url and join_url.strip() else None
    if uid:
        return uid + "|"
    if url:
        return "join:" + join_key(url)
    return "src:" + account_id + ":" + event_id


def series_key(ical_uid: str | None, series_id: str | None) -> str | None:
    """Series identity: the iCalUID (equal across accounts), else the vendor series id."""
    if ical_uid and ical_uid.strip():
        return ical_uid
    if series_id and series_id.strip():
        return series_id
    return None
