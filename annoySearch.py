"""Package count vectors with their original TMDB IDs for exact cosine lookup.

Run only against the project's trusted local pickle. SQLite row IDs and vector
positions come from the same offline export, before the runtime catalog reorder.
"""
import argparse
from pathlib import Path
import pickle

import numpy as np

from db import read_catalog


def build(vectors_path, catalog_path, output_path):
    with open(vectors_path, "rb") as source:
        vectors = pickle.load(source)
    with read_catalog(catalog_path) as conn:
        rows = list(conn.execute('SELECT "index", movie_id FROM movies ORDER BY "index"'))
    if [row["index"] for row in rows] != list(range(len(rows))):
        raise ValueError("Offline catalog indices must match vector positions")
    if vectors.shape != (len(rows), 5000) or vectors.min() < 0 or vectors.max() > 65535:
        raise ValueError("Unexpected count-vector shape or values")
    np.savez_compressed(output_path, movie_ids=np.array([row["movie_id"] for row in rows]),
                        vectors=vectors.astype(np.uint16))


if __name__ == "__main__":
    model = Path(__file__).resolve().parent / "model"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vectors", type=Path, default=model / "data/vectors.pkl")
    parser.add_argument("--catalog", type=Path, default=model / "movies.sqlite")
    parser.add_argument("--output", type=Path, default=model / "data/recommendation-vectors.npz")
    options = parser.parse_args()
    build(options.vectors, options.catalog, options.output)
