"""Read and cache region-specific TMDB media with explicit provider attribution."""

from functools import lru_cache
import json
import os
import re
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


@lru_cache(maxsize=1024)
def _fetch(mid, region, hour):
    token = os.environ.get("MOVIFY_TMDB_TOKEN", "").strip()
    if not token:
        return {}
    url = f"https://api.themoviedb.org/3/movie/{mid}?append_to_response=watch/providers,release_dates,videos"
    request = Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=3) as response:
            data = json.load(response)
    except (OSError, URLError, ValueError):
        return {}
    availability = data.get("watch/providers", {}).get("results", {}).get(region, {})
    certs = [
        r.get("certification")
        for entry in data.get("release_dates", {}).get("results", [])
        if entry.get("iso_3166_1") == region
        for r in entry.get("release_dates", [])
        if r.get("certification")
    ]
    trailers = [
        r["key"]
        for r in data.get("videos", {}).get("results", [])
        if r.get("site") == "YouTube"
        and r.get("type") == "Trailer"
        and re.fullmatch(r"[A-Za-z0-9_-]{11}", r.get("key", ""))
    ]
    return dict(
        providers={
            name: [p["provider_name"] for p in availability.get(key, [])]
            for key, name in [
                ("flatrate", "Subscription"),
                ("free", "Free"),
                ("rent", "Rent"),
                ("buy", "Buy"),
            ]
        },
        certification=certs[0] if certs else "",
        trailer=trailers[0] if trailers else "",
    )


def movie_media(mid, region):
    return _fetch(mid, region, int(time.time() // 3600))
