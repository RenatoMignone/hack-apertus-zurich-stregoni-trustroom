"""Install the permanent TrustRoom widgets (bills calendar, subscription tracker) on every demo customer's dashboard
and tidy the layout, so they are there before anyone opens the TrustRoom. Run after the containers are up:

    python src/scripts/setup_dashboards.py

Uses only the standard library. The demo users are the seed logins of the supplied banking API (synthetic data).
The TrustRoom does the same by itself whenever a customer opens it (POST /api/dashboard/setup).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request

BANK = os.getenv("BANKING_API_URL", "http://localhost:8000/api").rstrip("/")
TRUSTROOM = os.getenv("TRUSTROOM_URL", "http://localhost:3001").rstrip("/")
DEMO_USERS = ["lukas", "jana", "daniela", "marco"]


def post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"{}")


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def main() -> int:
    today = get(f"{BANK}/system/info").get("today")
    failed = 0
    for user in DEMO_USERS:
        try:
            token = post(f"{BANK}/auth/login", {"username": user, "password": f"{user}2026"})["token"]
            res = post(f"{TRUSTROOM}/api/dashboard/setup", {"context": {"access_token": token, "today": today}})
            print(f"{user}: permanent widgets on {res.get('dashboard_id')} ({', '.join(res.get('widgets') or [])})")
        except Exception as exc:  # keep going for the other customers
            failed += 1
            print(f"{user}: not set up ({exc})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
