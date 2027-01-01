"""Simple CRM adapter. Read one JSON event on stdin or request aggregate counts."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

BASE = "https://simple-crm.deltaops.tech/api/"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, key, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"X-API-Key": key, "Content-Type": "application/json"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=20) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "log", "summary"))
    action = parser.parse_args().action
    key = os.environ.get("FLEETGLASS_CRM_KEY")
    if not key:
        raise SystemExit("Missing FLEETGLASS_CRM_KEY")
    who = request("agent/whoami", key)
    scopes = who.get("scopes")
    if who.get("account_type") != "service" or scopes not in (["fleetglass:log"], ["fleetglass:summary"]):
        raise SystemExit("Expected a dedicated, single-scope Fleetglass account")
    if action == "check":
        return {"scope": scopes[0], "connected": True}
    if scopes != ["fleetglass:" + action]:
        raise SystemExit("Wrong bot role")
    if action == "summary":
        return request("fleetglass/summary", key)
    event = json.load(sys.stdin)
    if not isinstance(event, dict) or not event.get("event_id"):
        raise SystemExit("One event with a persistent event_id is required")
    return request("fleetglass/events", key, event)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"CRM HTTP {e.code}. Check event and access before retrying with the same event ID.")
    except (OSError, ValueError):
        raise SystemExit("CRM request failed or invalid JSON. Do not mark this event complete.")
