"""Movie catalog, popularity browse, and per-account recommendation ranking."""

from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
import gzip
import json
import re
from urllib.parse import urlsplit

import numpy as np
from rapidfuzz import process, fuzz

from db import read_catalog

MOODS = {
    "lighthearted": ("Lighthearted", {"Comedy", "Animation", "Family"}),
    "edge-of-your-seat": ("Edge of your seat", {"Thriller", "Crime", "Horror"}),
    "take-me-somewhere": ("Take me somewhere", {"Adventure", "Fantasy", "Science Fiction"}),
    "something-moving": ("Something moving", {"Drama", "Romance"}),
}


@dataclass(frozen=True)
class Movie:
    id: int
    title: str
    tagline: str
    overview: str
    genres: tuple
    cast: tuple
    director: str
    popularity: float
    year: str
    poster: str
    trailer: str
    language: str = ""
    countries: tuple = ()
    runtime: int = 0
    rating: float = 0
    imdb: float = 0
    votes: int = 0
    backdrop: str = ""
    certification: str = ""
    trend: int = 0


def split_tags(value):
    return tuple(part for part in (value or "").split("$") if part)


def safe_poster(value):
    value = value or ""
    if any(ord(char) < 33 for char in value):
        return ""
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    return value if url.scheme == "https" and url.hostname and not url.username else ""


class Catalog:
    def __init__(self, data_path):
        self.data_path = Path(data_path)
        self.release_path = self.data_path
        pointer = self.data_path / "active-model.txt"
        if pointer.exists():
            self.release_path = self.data_path / "versions" / pointer.read_text(encoding="ascii").strip()
        self.movies = {}
        with read_catalog(self.data_path / "movies.sqlite") as conn:
            for row in conn.execute('SELECT * FROM movies ORDER BY "index"'):
                poster = safe_poster(row["poster_path"])
                trailer = row["trailer_key"] or ""
                self.movies.setdefault(
                    row["movie_id"],
                    Movie(
                        row["movie_id"],
                        row["title"],
                        row["tagline"] or "",
                        row["overview"] or "",
                        split_tags(row["genres"]),
                        split_tags(row["cast"]),
                        ", ".join(split_tags(row["crew"])),
                        row["popularity"] or 0,
                        str(row["release_date"] or "")[:4],
                        poster,
                        trailer if re.fullmatch(r"[A-Za-z0-9_-]{11}", trailer) else "",
                    ),
                )
        old_cast = Counter(name for movie in self.movies.values() for name in movie.cast).most_common(25)
        old_genres = {genre for movie in self.movies.values() for genre in movie.genres}
        with gzip.open(self.release_path / "catalog-extra.json.gz", "rt", encoding="utf-8") as file:
            snapshot = json.load(file)
        self.refreshed = snapshot["refreshed"]
        for row in snapshot["movies"].values():
            old = self.movies.get(row["id"])
            trailer = row.get("trailer") or (old.trailer if old else "")
            self.movies[row["id"]] = Movie(
                row["id"],
                row["title"],
                row.get("tagline", ""),
                row.get("overview", ""),
                tuple(row.get("genres", [])),
                tuple(row.get("cast", [])),
                row.get("director", ""),
                row.get("popularity", 0),
                row["year"],
                safe_poster(row.get("poster")) or (old.poster if old else ""),
                trailer if re.fullmatch(r"[A-Za-z0-9_-]{11}", trailer) else "",
                row.get("language", ""),
                tuple(row.get("countries", [])),
                row.get("runtime", 0),
                row.get("rating", 0),
                row.get("imdb", 0),
                row.get("votes", 0),
                safe_poster(row.get("backdrop")),
                row.get("certification", ""),
                row.get("trend", 0),
            )
        self.popular = sorted(self.movies.values(), key=lambda movie: (-movie.popularity, movie.id))
        self.languages = sorted({m.language for m in self.popular if m.language})
        self.countries = sorted({c for m in self.popular for c in m.countries})
        self.titles = {m.id: m.title.casefold() for m in self.popular}
        self.genres = sorted(old_genres | {genre for movie in self.popular for genre in movie.genres})
        self.years = sorted({movie.year for movie in self.popular if movie.year.isdigit()}, reverse=True)
        self.cast = [name for name, _ in old_cast]

    def suggest(self, query, limit=8):
        text = query.strip().casefold()
        if not text:
            return []
        exact = [mid for mid, title in self.titles.items() if text in title]
        exact.sort(key=lambda mid: (self.titles[mid] != text, not self.titles[mid].startswith(text)))
        if len(exact) < limit:
            for _, _, mid in process.extract(
                text, self.titles, scorer=fuzz.WRatio, score_cutoff=72, limit=limit
            ):
                if mid not in exact:
                    exact.append(mid)
        return [self.movies[mid] for mid in exact[:limit]]

    def browse(self, query="", genre="", year="", mood="", limit=24, offset=0):
        search = query.casefold().split()
        mood_genres = MOODS[mood][1] if mood else set()
        matches = []
        for movie in self.popular:
            if (genre and genre not in movie.genres) or (year and year != movie.year):
                continue
            if mood_genres and mood_genres.isdisjoint(movie.genres):
                continue
            if search:
                searchable = " ".join((movie.title, *movie.cast, movie.director)).casefold()
                if not all(word in searchable for word in search):
                    continue
            matches.append(movie)
        return matches[offset : offset + limit]

    @cached_property
    def vector_index(self):
        with np.load(self.data_path / "recommendation-vectors.npz", allow_pickle=False) as archive:
            vectors = archive["vectors"].astype(np.float32)
            ids = archive["movie_ids"].tolist()
        if vectors.shape != (len(ids), 5000):
            raise ValueError("Unexpected count-vector dimensions")
        positions = {}
        for index, movie_id in enumerate(ids):
            if movie_id in self.movies:
                positions.setdefault(movie_id, index)
        selected = vectors[list(positions.values())]
        lengths = np.linalg.norm(selected, axis=1, keepdims=True)
        selected /= np.maximum(lengths, 1)
        return list(positions), {movie_id: i for i, movie_id in enumerate(positions)}, selected

    def similar(self, movie, limit=6):
        ids, positions, vectors = self.vector_index
        if movie.id in positions:
            scores = vectors @ vectors[positions[movie.id]]
            scores[positions[movie.id]] = -1
            order = np.argsort(-scores, kind="stable")
            return [self.movies[ids[i]] for i in order if scores[i] > 0][:limit]
        return [
            item for item in self.popular if item.id != movie.id and set(item.genres) & set(movie.genres)
        ][:limit]

    def personalized(self, genres, cast, library, limit=6):
        liked_genres = Counter()
        seen = {row["movie_id"] for row in library if row["watched"] or row["rating"]}
        for row in library:
            movie = self.movies.get(row["movie_id"])
            if movie and (row["rating"] or 0) >= 4:
                liked_genres.update(movie.genres)
        ranked = []
        for movie in self.popular:
            if movie.id in seen:
                continue
            matching_genres = sorted(set(genres).intersection(movie.genres))
            matching_cast = sorted(set(cast).intersection(movie.cast))
            learned = sum(liked_genres[genre] for genre in movie.genres)
            score = 2 * len(matching_genres) + 3 * len(matching_cast) + min(learned, 5)
            reasons = matching_genres + matching_cast
            if learned:
                reasons.append("Similar to films you rated highly")
            ranked.append((score, movie, ", ".join(reasons) if reasons else "Popular in the catalog"))
        ranked.sort(key=lambda item: (-item[0], -item[1].popularity, item[1].id))
        return [(movie, reason) for _score, movie, reason in ranked[:limit]]
