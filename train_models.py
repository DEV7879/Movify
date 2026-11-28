"""Build the semantic search index and collaborative models on public MovieLens ratings."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import sqlite3
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# Keep small offline matrix operations predictable on college laptops.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.utils.extmath import randomized_svd

from refresh_catalog import DATA


def normalize(rows):
    return rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-8)


def text_index(movies):
    ids = np.array(sorted(movies))
    docs = []
    for mid in ids:
        m = movies[mid]
        tags = [
            m["title"],
            m.get("overview", ""),
            " ".join(m.get("genres", [])),
            " ".join(m.get("cast", [])),
            m.get("director", ""),
            m.get("keywords", ""),
        ]
        docs.append(" ".join(tags))
    tf = TfidfVectorizer(max_features=18000, stop_words="english", sublinear_tf=False, dtype=np.float32)
    sparse = tf.fit_transform(docs)
    lsa = TruncatedSVD(96, random_state=17)
    vectors = normalize(lsa.fit_transform(sparse))
    return dict(
        ids=ids,
        semantic=vectors,
        words=tf.get_feature_names_out().astype(str),
        projection=lsa.components_.T * tf.idf_[:, None],
    )


def read_ratings(path, catalog):
    with zipfile.ZipFile(path) as archive:

        def rows(name):
            with archive.open("ml-latest-small/" + name + ".csv") as file:
                yield from csv.DictReader(io.TextIOWrapper(file, encoding="utf-8"))

        links = {
            r["movieId"]: int(r["tmdbId"])
            for r in rows("links")
            if r["tmdbId"] and int(r["tmdbId"]) in catalog
        }
        histories = defaultdict(dict)
        for r in rows("ratings"):
            if r["movieId"] in links:
                mid = links[r["movieId"]]
                histories[int(r["userId"])][mid] = (int(r["timestamp"]), float(r["rating"]), mid)
    item_ids = sorted({mid for history in histories.values() for mid in history})
    positions = {mid: i for i, mid in enumerate(item_ids)}
    train = np.zeros((len(histories), len(item_ids)), np.float32)
    holdout = []
    for user, history in enumerate(histories.values()):
        ordered = sorted(history.values())
        cut = max(1, int(len(ordered) * 0.8))
        for _, rating, mid in ordered[:cut]:
            train[user, positions[mid]] = rating
        holdout.append([(positions[mid], rating) for _, rating, mid in ordered[cut:]])
    return np.array(item_ids), train, holdout


def fit_model(ratings):
    mask = ratings > 0
    counts = mask.sum(axis=0)
    baseline = ((ratings.sum(axis=0) + 10 * ratings[mask].mean()) / (counts + 10)).astype(np.float32)
    residual = np.where(mask, ratings - baseline, 0)
    _, _, vt = randomized_svd(residual, n_components=32, random_state=17)
    rng = np.random.default_rng(17)
    encoder = rng.normal(0, 0.025, (ratings.shape[1], 32)).astype("f")
    decoder = encoder.T.copy()
    for epoch in range(30):
        for batch in np.array_split(rng.permutation(len(ratings)), 16):
            x = residual[batch]
            noisy = x * (rng.random(x.shape, dtype=np.float32) > 0.25)
            hidden = np.tanh(noisy @ encoder)
            err = (hidden @ decoder - x) * mask[batch]
            grad = (err @ decoder.T) * (1 - hidden**2)
            step = 0.06 / len(batch)
            decoder -= step * (hidden.T @ err + 0.02 * decoder)
            encoder -= step * (noisy.T @ grad + 0.02 * encoder)
    return dict(baseline=baseline, factors=vt.T, encoder=encoder, decoder=decoder)


def evaluate(train, held, model, embeddings, k=10):
    baseline = model["baseline"]
    metrics = defaultdict(list)
    errors = []
    covered = set()
    for i, truth in enumerate(held):
        if not truth:
            continue
        x = np.where(train[i] > 0, train[i] - baseline, 0)
        prediction = np.clip(baseline + np.tanh(x @ model["encoder"]) @ model["decoder"], 1, 5)
        errors.extend(float(prediction[j] - rating) for j, rating in truth)
        relevant = {j for j, rating in truth if rating >= 4}
        if not relevant:
            continue
        prediction[train[i] > 0] = -np.inf
        top = np.argsort(-prediction, kind="stable")[:k]
        covered.update(top)
        hits = np.array([j in relevant for j in top], dtype=float)
        weights = 1 / np.log2(np.arange(2, k + 2))
        metrics["Precision@10"].append(hits.mean())
        metrics["Recall@10"].append(hits.sum() / len(relevant))
        metrics["MAP@10"].append((hits * hits.cumsum() / np.arange(1, k + 1)).sum() / min(k, len(relevant)))
        metrics["NDCG@10"].append((weights * hits).sum() / weights[: min(k, len(relevant))].sum())
        sim = embeddings[top] @ embeddings[top].T
        metrics["Intra-list diversity"].append(1 - sim[np.triu_indices(k, 1)].mean())
    report = {name: float(np.mean(vals)) for name, vals in metrics.items()}
    report.update(
        RMSE=float(np.sqrt(np.mean(np.square(errors)))),
        MAE=float(np.mean(np.abs(errors))),
        coverage=len(covered) / train.shape[1],
    )
    return report


def build(ratings_file, output=DATA):
    with gzip.open(output / "catalog-extra.json.gz", "rt", encoding="utf-8") as file:
        movies = {int(k): v for k, v in json.load(file)["movies"].items()}
    with sqlite3.connect(DATA / "movies.sqlite") as db:
        for mid, title, overview, genres, cast, director, keywords in db.execute(
            'SELECT movie_id,title,overview,genres,"cast",crew,keywords FROM movies'
        ):
            movies.setdefault(
                mid,
                dict(
                    title=title,
                    overview=overview or "",
                    genres=genres.split("$"),
                    cast=cast.split("$"),
                    director=director,
                    keywords=keywords,
                ),
            )
    text = text_index(movies)
    ids, train, held = read_ratings(ratings_file, movies)
    validation = fit_model(train)
    scores = evaluate(train, held, validation, text["semantic"][np.searchsorted(text["ids"], ids)])
    report = dict(
        model="Denoising ratings autoencoder",
        metrics=scores,
        users=len(train),
        items=len(ids),
        train=int(np.count_nonzero(train)),
        test=sum(map(len, held)),
        split="Each user's latest 20% held out chronologically. Ranking uses held-out ratings of at least 4 stars.",
    )
    for i, truth in enumerate(held):
        for j, value in truth:
            train[i, j] = value
    model = fit_model(train)
    path = output / "discovery-model.npz"
    staged = path.with_suffix(".building.npz")
    np.savez_compressed(staged, **text, cf_ids=ids, ratings=(train * 2).astype("uint8"), **model)
    staged.replace(path)
    version = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    report.update(version=version, built=datetime.now(timezone.utc).isoformat())
    (output / "evaluation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    with (output / "experiments.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(report) + "\n")
    print(json.dumps(report))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ratings_zip", type=Path)
    build(parser.parse_args().ratings_zip)
