"""Serving code for the movie discovery models. Arrays use explicit TMDB IDs."""

from functools import lru_cache
import json
import re

import numpy as np
from threadpoolctl import threadpool_limits

MODES = {
    "hybrid": "Hybrid",
    "popular": "Popularity",
    "content": "Content",
    "user": "User collaborative",
    "item": "Item collaborative",
    "svd": "Matrix factorization (SVD)",
    "neural": "Ratings autoencoder",
}


def unit(v):
    return v / max(float(np.linalg.norm(v)), 1e-8)


class Engine:
    def __init__(self, catalog):
        self.catalog = catalog
        self.report = json.loads((catalog.release_path / "evaluation.json").read_text())
        with np.load(catalog.release_path / "discovery-model.npz", allow_pickle=False) as model:
            self.ids = model["ids"]
            self.vectors = model["semantic"]
            self.words = dict(zip(model["words"], range(len(model["words"]))))
            self.projection = model["projection"]
            self.cf_ids = model["cf_ids"]
            self.ratings = model["ratings"].astype(np.float32) * 0.5
            self.baseline = model["baseline"]
            self.factors = model["factors"]
            self.encoder = model["encoder"]
            self.decoder = model["decoder"]
        self.positions = {int(mid): i for i, mid in enumerate(self.ids)}
        self.cf_positions = {int(mid): i for i, mid in enumerate(self.cf_ids)}
        self.cf_rows = np.array([self.positions[i] for i in self.cf_ids])
        self.centered = np.where(self.ratings > 0, self.ratings - 3, 0)
        self.norms = np.maximum(np.linalg.norm(self.centered, axis=1), 1e-8)
        self.likes = (self.ratings >= 4).astype("f")
        self.like_norms = np.maximum(np.sqrt(self.likes.sum(axis=0)), 1)
        self.movies = [catalog.movies[mid] for mid in self.ids]
        self.popularity = np.array([self.pop_score(m) for m in self.movies])
        self.novelty = 1 - np.minimum(1, np.log1p([m.votes for m in self.movies]) / 10)
        # These are small query vectors. Large BLAS thread pools slow down web requests.
        self.thread_limit = threadpool_limits(limits=1, user_api="blas")

    @staticmethod
    def pop_score(m):
        bayes = (m.rating * m.votes + 6 * 100) / (m.votes + 100) / 10
        return (
            0.55 * bayes
            + 0.20 * min(np.log1p(m.popularity) / 6, 1)
            + (0.25 / (1 + m.trend / 30) if m.trend else 0)
        )

    def semantic_query(self, text):
        words = re.findall(r"\b\w\w+\b", text.casefold())
        positions = [self.words[w] for w in words if w in self.words]
        return unit(self.projection[positions].sum(axis=0)) if positions else None

    @lru_cache(maxsize=512)
    def similar(self, mid, k=6):
        scores = self.vectors @ self.vectors[self.positions[mid]]
        scores[self.positions[mid]] = -np.inf
        return [(self.movies[i], float(scores[i])) for i in np.argsort(-scores)[:k]]

    def collaborative(self, ratings, mode):
        pairs = [(self.cf_positions[mid], v) for mid, v in ratings.items() if mid in self.cf_positions]
        if not pairs:
            return None
        cols = np.array([j for j, _ in pairs])
        values = np.array([v for _, v in pairs], dtype="f")
        if mode in ("hybrid", "user"):
            weights = (self.centered[:, cols] @ unit(values - 3)) / self.norms
            best = np.argsort(-weights)[:30]
            best = best[weights[best] > 0]
            if not len(best):
                return None
            w = weights[best]
            rated = self.ratings[best]
            support = w @ (rated > 0).astype("f")
            prediction = (w @ rated + 0.2 * self.baseline) / (support + 0.2)
        elif mode == "item":
            liked = cols[values >= 4]
            if not len(liked):
                return None
            sim = (self.likes[:, liked].T @ self.likes) / (self.like_norms[liked, None] * self.like_norms)
            return sim.mean(axis=0)
        else:
            residual = values - self.baseline[cols]
            if mode == "svd":
                basis = self.factors[cols]
                taste = np.linalg.solve(basis.T @ basis + 0.04 * np.eye(basis.shape[1]), basis.T @ residual)
                prediction = self.baseline + self.factors @ taste
            else:
                prediction = self.baseline + np.tanh(residual @ self.encoder[cols]) @ self.decoder
        return np.clip(prediction / 5, 0, 1)

    def recommend(self, mode, k, diversity, seeds, prompt, history, genres, cast, languages):
        seen = {r["movie_id"] for r in history if r["watched"] or r["rating"] or r["dismissed"]} | set(seeds)
        ratings = {r["movie_id"]: r["rating"] / 2 for r in history if r["rating"]}
        positive = [
            r["movie_id"] for r in history if (r["rating"] or 0) >= 8 or (r["watched"] and not r["rating"])
        ]
        negatives = [r["movie_id"] for r in history if r["dismissed"] or (r["rating"] and r["rating"] <= 4)]
        taste = [self.vectors[self.positions[mid]] for mid in [*seeds, *positive] if mid in self.positions]
        query = self.semantic_query(prompt) if prompt else None
        if query is not None:
            taste.append(query)
        content = (
            np.maximum(0, self.vectors @ unit(np.mean(taste, axis=0)))
            if taste
            else np.zeros(len(self.movies))
        )
        genres, cast, languages = set(genres), set(cast), set(languages)
        if genres or cast or languages:
            preferences = np.array(
                [
                    min(
                        1,
                        (
                            len(genres.intersection(m.genres))
                            + 0.9 * len(cast.intersection(m.cast))
                            + (m.language in languages)
                        )
                        / 2,
                    )
                    for m in self.movies
                ]
            )
            content = 0.7 * content + 0.3 * preferences if taste else preferences
        fallback = ""
        if mode == "popular":
            score = self.popularity.copy()
        elif mode == "content":
            score = content.copy()
            if not score.any():
                score = self.popularity.copy()
                fallback = "Popular movies until you choose genres or rate a movie."
        else:
            cf = self.collaborative({**ratings, **dict.fromkeys(seeds, 5)}, mode)
            if mode == "hybrid":
                score = 0.65 * content + 0.35 * self.popularity if content.any() else self.popularity.copy()
                if cf is not None:
                    score[self.cf_rows] = 0.65 * score[self.cf_rows] + 0.35 * cf
                elif not content.any():
                    fallback = "Popularity for a new profile."
            elif cf is None:
                score = self.popularity.copy()
                fallback = "Popularity fallback. Rate movies with audience ratings to personalize these picks."
            else:
                score = np.full(len(self.movies), -np.inf)
                score[self.cf_rows] = cf
        neg = [self.positions[mid] for mid in negatives if mid in self.positions]
        if neg:
            score -= 0.35 * np.maximum(0, self.vectors @ unit(self.vectors[neg].mean(axis=0)))
        d = diversity / 100
        score += d * 0.10 * self.novelty
        for mid in seen:
            if mid in self.positions:
                score[self.positions[mid]] = -np.inf
        pool = np.argsort(-score, kind="stable")[: max(150, k)]
        pool = pool[np.isfinite(score[pool])]
        base = score[pool].copy()
        penalties = np.zeros(len(pool))
        picks = []
        for _ in range(min(k, len(pool))):
            effective = base - 0.35 * d * penalties
            j = int(np.argmax(effective))
            i = pool[j]
            movie = self.movies[i]
            reason = []
            if mode in ("content", "hybrid") and not fallback:
                reason.extend(sorted(genres.intersection(movie.genres)))
                reason.extend(sorted(cast.intersection(movie.cast)))
                if movie.language in languages:
                    reason.append("Preferred language")
                if positive:
                    reason.append(
                        "Similar to films you rated highly"
                        if any(v >= 4 for v in ratings.values())
                        else "Similar to watched films"
                    )
                if seeds:
                    reason.append("Similar to your favorites")
                if query is not None:
                    reason.append("Matches your plot query")
                for seed in seeds:
                    if movie.director and movie.director == self.catalog.movies[seed].director:
                        reason.append("Same director: " + movie.director)
                        break
            if mode in ("user", "item", "svd", "neural") and not fallback:
                reason.append(MODES[mode] + " rating signal")
            if mode == "hybrid" and cf is not None and movie.id in self.cf_positions:
                reason.append("Audience ratings")
            picks.append(
                dict(
                    movie=movie,
                    score=round(float(np.clip(effective[j], 0, 1)) * 100),
                    reason=" · ".join(reason) or ("Trending" if movie.trend else "Catalog popularity"),
                )
            )
            base[j] = -np.inf
            if d:
                penalties = np.maximum(penalties, self.vectors[pool] @ self.vectors[i])
        return picks, fallback
