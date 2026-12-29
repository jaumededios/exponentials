"""Skip redundant scheduled work; redeploy if Pages missed a data commit."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import urllib.request
from pathlib import Path

SERIES = Path(__file__).resolve().parents[1] / "site/exponentials/data/series.json"
PUBLIC_SERIES = "https://jaume.dedios.cat/exponentials/data/series.json"


def newest_refreshable_week(today):
    # Match the builder: give the preceding Sunday a full day to settle.
    return today - dt.timedelta(days=today.weekday() + (14 if today.weekday() == 0 else 7))


def decision(event, today, committed, fetch):
    if event != "schedule":
        return True, True
    payload = json.loads(committed)
    latest = dt.date.fromisoformat(payload["latest_complete_week"])
    if latest < newest_refreshable_week(today):
        return True, True
    # Always do one end-of-cycle Thursday recheck, even when Tuesday published:
    # late/backfilled announcements can still change that week's counts.
    through = payload.get("api_refresh", {}).get("oai_datestamps_through", "")
    if today.weekday() == 3 and through < today.isoformat():
        return True, True
    try:
        deployed = fetch()
    except (OSError, ValueError) as error:
        print(f"Couldn't confirm the live site: {error}; retrying publication.")
        return False, True
    return False, deployed != committed


def main():
    event = os.environ["EVENT_NAME"]
    committed = SERIES.read_bytes()
    digest = hashlib.sha256(committed).hexdigest()

    def fetch():
        req = urllib.request.Request(
            f"{PUBLIC_SERIES}?check={digest}", headers={"Cache-Control": "no-cache"}
        )
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.read(len(committed) + 1)

    refresh, deploy = decision(event, dt.datetime.now(dt.UTC).date(), committed, fetch)
    print(f"Refresh needed: {refresh}; deploy needed: {deploy}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"refresh={str(refresh).lower()}\ndeploy={str(deploy).lower()}\n")


if __name__ == "__main__":
    main()
