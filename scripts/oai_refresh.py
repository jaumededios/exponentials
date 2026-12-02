"""Read bounded update-date windows from arXiv's official bulk metadata feed."""
from __future__ import annotations

import datetime as dt
import email.utils
import urllib.parse
import urllib.request
from dataclasses import dataclass

ENDPOINT = "https://oaipmh.arxiv.org/oai"
OAI = "{http://www.openarchives.org/OAI/2.0/}"
RAW = "{http://arxiv.org/OAI/arXivRaw/}"


@dataclass(frozen=True)
class Record:
    identifier: str
    published: dt.date | None
    categories: str


def records(start, until, fetch, pause):
    """Walk to a terminal cursor, rejecting inconsistent or truncated pages."""
    token = ""
    seen_tokens = set()
    seen_records = set()
    expected_total = None
    offset = 0
    while True:
        query = {"verb": "ListRecords"}
        query.update({"resumptionToken": token} if token else
                     {"metadataPrefix": "arXivRaw", "from": start.isoformat(),
                      "until": until.isoformat()})
        request = urllib.request.Request(
            ENDPOINT + "?" + urllib.parse.urlencode(query),
            headers={"User-Agent": "Exponentials/2.0 (+https://github.com/jaumededios/exponentials)"},
        )
        root = fetch(request)
        if root.tag != OAI + "OAI-PMH":
            raise ValueError("Not an OAI-PMH response")
        as_of = dt.datetime.fromisoformat(root.findtext(OAI + "responseDate", "").replace("Z", "+00:00"))
        if as_of.tzinfo is None or as_of.astimezone(dt.UTC).date() < until:
            raise ValueError("OAI response predates the end of the metadata window")
        error = root.find(OAI + "error")
        if error is not None:
            if not token and error.get("code") == "noRecordsMatch":
                return
            raise ValueError(f"arXiv OAI rejected metadata window: {error.get('code')}")
        page = root.find(OAI + "ListRecords")
        if page is None:
            raise ValueError("OAI response omitted ListRecords")
        entries = page.findall(OAI + "record")
        if not entries:
            raise ValueError("Unexpected empty OAI page")
        successor = page.find(OAI + "resumptionToken")
        if successor is not None:
            if successor.get("cursor") is not None and int(successor.get("cursor")) != offset:
                raise ValueError("Noncontiguous OAI cursor")
            if successor.get("completeListSize") is not None:
                total = int(successor.get("completeListSize"))
                if expected_total is not None and total != expected_total:
                    raise ValueError("OAI enumeration size changed")
                expected_total = total
        for entry in entries:
            header = entry.find(OAI + "header")
            if header is None:
                raise ValueError("OAI record has no header")
            identifier = header.findtext(OAI + "identifier", "").removeprefix("oai:arXiv.org:")
            stamp = dt.date.fromisoformat(header.findtext(OAI + "datestamp", ""))
            if not identifier or identifier in seen_records or not start <= stamp <= until:
                raise ValueError("Unexpected OAI record identifier or datestamp")
            seen_records.add(identifier)
            if header.get("status") == "deleted":
                yield Record(identifier, None, "")
                continue
            raw = entry.find(f"{OAI}metadata/{RAW}arXivRaw")
            if raw is None or raw.findtext(RAW + "id") != identifier:
                raise ValueError("OAI metadata is missing or misidentified")
            first = raw.findall(f"{RAW}version[@version='v1']")
            if len(first) != 1:
                raise ValueError(f"Expected one v1 date for {identifier}")
            timestamp = email.utils.parsedate_to_datetime(first[0].findtext(RAW + "date"))
            if timestamp.tzinfo is None:
                raise ValueError(f"v1 timestamp has no timezone for {identifier}")
            cats = raw.findtext(RAW + "categories", "").strip()
            if not cats:
                raise ValueError(f"OAI record has no categories: {identifier}")
            yield Record(identifier, timestamp.astimezone(dt.UTC).date(), cats)
        offset += len(entries)
        token = ((successor.text or "") if successor is not None else "").strip()
        if not token:
            if expected_total is not None and offset != expected_total:
                raise ValueError("OAI enumeration ended before all records arrived")
            return
        if token in seen_tokens or (expected_total is not None and offset >= expected_total):
            raise ValueError("Invalid continuation in OAI enumeration")
        seen_tokens.add(token)
        pause()
