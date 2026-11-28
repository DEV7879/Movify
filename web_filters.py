"""Validation and filtering shared by discovery pages."""

from flask import abort
from utilityFunctions import MOODS


def bounded(args, name, default, low, high, kind=int):
    raw = args.get(name, "")
    try:
        value = kind(raw) if raw else default
        if not low <= value <= high:
            raise ValueError
        return value
    except ValueError:
        abort(400, f"Invalid {name.replace('_', ' ')}.")


def search_catalog(catalog, args):
    q = args.get("q", "").strip()[:120]
    values = {
        key: args.get(key, "")
        for key in ("genre", "exclude", "year", "mood", "language", "country", "sort", "length", "decade")
    }
    options = {
        "genre": catalog.genres,
        "exclude": catalog.genres,
        "year": catalog.years,
        "mood": MOODS,
        "language": catalog.languages,
        "country": catalog.countries,
        "sort": ["popularity", "rating", "newest", "title"],
        "length": ["short", "medium", "long"],
        "decade": [str(y) for y in range(1880, 2100, 10)],
    }
    for name, allowed in options.items():
        if values[name] and values[name] not in allowed:
            abort(400, "Invalid " + name)
    minimum = bounded(args, "min_rating", 0, 0, 10, float)
    min_imdb = bounded(args, "min_imdb", 0, 0, 10, float)
    votes = bounded(args, "min_votes", 0, 0, 10000000)
    matches = catalog.browse(q, values["genre"], values["year"], values["mood"], limit=len(catalog.movies))
    if q and not matches:
        matches = catalog.suggest(q, 30)

    def accepts(m):
        v = values
        if v["genre"] and v["genre"] not in m.genres or v["exclude"] in m.genres:
            return False
        if v["year"] and m.year != v["year"] or v["decade"] and m.year[:3] != v["decade"][:3]:
            return False
        if v["country"] and v["country"] not in m.countries or v["language"] and v["language"] != m.language:
            return False
        if v["mood"] and MOODS[v["mood"]][1].isdisjoint(m.genres):
            return False
        if v["length"] and (
            not m.runtime
            or ("short" if m.runtime < 90 else "long" if m.runtime >= 150 else "medium") != v["length"]
        ):
            return False
        return m.rating >= minimum and m.imdb >= min_imdb and m.votes >= votes

    matches = [m for m in matches if accepts(m)]
    if values["sort"] == "title":
        matches.sort(key=lambda m: m.title.casefold())
    elif values["sort"] == "newest":
        matches.sort(key=lambda m: m.year, reverse=True)
    elif values["sort"] == "rating":
        matches.sort(key=lambda m: (m.rating, m.votes), reverse=True)
    return matches, q, values
