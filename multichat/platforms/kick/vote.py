# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Corrgan
"""Voting in Kick polls and predictions with the website login taken over from a browser
(accounts/web.py keeps the cookies and explains the approach; ui/vote.py decides when).

Seen in Nov 2026 (requests recorded from the website while voting):
  POST kick.com/api/v2/channels/<slug>/polls/vote        {"id": <option index>}
  POST kick.com/api/v2/channels/<slug>/predictions/vote  {"outcome_id", "amount"} (from the website code)
"""
from __future__ import annotations

import asyncio
from urllib.parse import unquote

from ...accounts.oauth import ApiError
from ...accounts.web import NotLoggedIn
from ...core.i18n import _


def _post(web, path: str, body: dict) -> dict:
    """kick.com sits behind Cloudflare: like the reader, through curl_cffi with a browser fingerprint."""
    from curl_cffi import requests as cf  # type: ignore

    jar = web.cookies("kick")
    if not jar.get("session_token"):
        raise NotLoggedIn(_("No Kick website login – take it over under Accounts"))
    headers = {"Accept": "application/json", "Content-Type": "application/json", "Origin": "https://kick.com",
               "Referer": "https://kick.com/", "X-App-Platform": "web",
               "Authorization": "Bearer " + unquote(jar["session_token"])}
    if jar.get("XSRF-TOKEN"):
        headers["X-XSRF-TOKEN"] = unquote(jar["XSRF-TOKEN"])
    r = cf.post(f"https://kick.com/api/v2{path}", json=body, headers=headers, cookies=jar,
                impersonate="chrome", timeout=15)
    try:
        data = r.json()
    except ValueError:
        data = {}
    status = (data.get("status") or {}) if isinstance(data, dict) else {}
    if r.status_code != 200 or status.get("error"):
        raise ApiError(f"Kick ({r.status_code}): {status.get('message') or r.text[:200]}", status=r.status_code)
    return data


async def poll(web, slug: str, option: int) -> None:
    await asyncio.to_thread(_post, web, f"/channels/{slug}/polls/vote", {"id": option})


async def prediction(web, slug: str, outcome: str, amount: int) -> None:
    await asyncio.to_thread(_post, web, f"/channels/{slug}/predictions/vote",
                            {"outcome_id": outcome, "amount": amount})
