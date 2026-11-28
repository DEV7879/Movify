"""Refresh a bounded catalog for the college demo from public, ID-linked sources."""

import argparse
import csv
from datetime import date, datetime, timezone
import gzip
import heapq
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from shutil import copyfileobj

DATA = Path(__file__).resolve().parent / "model/data"
SOURCES = {
    "movies.csv": "https://huggingface.co/datasets/Joohnnn/TMDB-IMDB-Movies-Dataset/resolve/main/TMDB%20%20IMDB%20Movies%20Dataset.csv?download=true",
    "recent.json": "https://v3-cinemeta.strem.io/catalog/movie/top.json",
    "ratings.zip": "https://files.grouplens.org/datasets/movielens/ml-latest-small.zip",
}


def fetch(cache):
    cache.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        target = cache / name
        with urlopen(Request(url, headers={"User-Agent": "MovifyCollege/2.0"}), timeout=120) as response:
            with target.with_suffix(".part").open("wb") as output:
                copyfileobj(response, output)
        target.with_suffix(".part").replace(target)
    fetch_more_titles(cache)


def fetch_more_titles(cache):
    rows = []
    for skip in (50, 100, 150, 200, 250):
        url = f"https://v3-cinemeta.strem.io/catalog/movie/top/skip={skip}.json"
        with urlopen(Request(url, headers={"User-Agent": "MovifyCollege/2.0"}), timeout=30) as response:
            rows.extend(json.load(response)["metas"])
    (cache / "recent-pages.json").write_text(json.dumps(rows), encoding="utf-8")


def parts(value):
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def image(path, size):
    return f"https://image.tmdb.org/t/p/{size}{path}" if path.startswith("/") else ""


def number(value):
    try:
        return float(value or 0)
    except ValueError:
        return 0


def build(cache, output=DATA):
    with sqlite3.connect(DATA / "movies.sqlite") as db:
        original = {row[0] for row in db.execute("SELECT movie_id FROM movies")}
    today = date.today().isoformat()
    original_rows, popular, recent = {}, [], []
    with (cache / "movies.csv").open(encoding="utf-8-sig", newline="") as source:
        for n, row in enumerate(csv.DictReader(source)):
            if (
                row["adult"].lower() == "true"
                or row["status"] != "Released"
                or not row["release_date"]
                or row["release_date"] > today
            ):
                continue
            mid = int(row["id"])
            votes = int(number(row["vote_count"]))
            is_recent = row["release_date"][:4] >= str(date.today().year - 2)
            heap, capacity = (recent, 1500) if is_recent else (popular, 9000)
            if mid not in original and len(heap) == capacity and votes <= heap[0][0]:
                continue
            movie = dict(
                id=mid,
                title=row["title"],
                year=row["release_date"][:4],
                overview=row["overview"],
                genres=parts(row["genres"]),
                cast=parts(row["cast"])[:8],
                director=row["directors"],
                keywords=row["keywords"],
                language=row["original_language"],
                countries=parts(row["production_countries"]),
                runtime=int(number(row["runtime"])),
                rating=number(row["vote_average"]),
                votes=votes,
                imdb=number(row["averageRating"]),
                popularity=number(row["popularity"]),
                poster=image(row["poster_path"], "w342"),
                backdrop=image(row["backdrop_path"], "w780"),
                tagline=row["tagline"],
            )
            if mid in original:
                original_rows[mid] = movie
            elif len(heap) < capacity:
                heapq.heappush(heap, (votes, n, movie))
            else:
                heapq.heapreplace(heap, (votes, n, movie))
    rows = {m["id"]: m for _, _, m in popular + recent}
    rows.update(original_rows)
    feed = json.loads((cache / "recent.json").read_text(encoding="utf-8"))["metas"]
    if (cache / "recent-pages.json").exists():
        feed.extend(json.loads((cache / "recent-pages.json").read_text(encoding="utf-8")))
    ranked = set()
    for rank, item in enumerate(feed, 1):
        mid = item.get("moviedb_id")
        if not mid or not str(mid).isdigit() or not str(item.get("year", "")).isdigit():
            continue
        mid = int(mid)
        if int(item["year"]) > date.today().year:
            continue
        m = rows.setdefault(
            mid,
            dict(
                id=mid,
                title=item["name"],
                year=str(item["year"]),
                genres=item.get("genres") or [],
                overview=item.get("description") or "",
                cast=item.get("cast") or [],
                director=", ".join(item.get("director") or []),
                countries=parts(item.get("country")),
                runtime=int(number(str(item.get("runtime", "")).split(" ")[0])),
                poster=item.get("poster") or "",
                backdrop=item.get("background") or "",
                imdb=number(item.get("imdbRating")),
            ),
        )
        if mid not in ranked:
            m["trend"] = rank
            ranked.add(mid)
        trailers = item.get("trailers") or []
        if trailers:
            m["trailer"] = trailers[0].get("source", "")
        m["certification"] = item.get("mpaaRating") or ""
    target = output / "catalog-extra.json.gz"
    with gzip.open(target.with_suffix(".tmp"), "wt", encoding="utf-8") as f:
        json.dump(
            dict(refreshed=datetime.now(timezone.utc).date().isoformat(), movies=rows),
            f,
            separators=(",", ":"),
        )
    target.with_suffix(".tmp").replace(target)
    print("Metadata rows", len(rows), "trending", sum("trend" in row for row in rows.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cache", type=Path)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    if args.download:
        fetch(args.cache)
    from train_models import build as train

    versions = DATA / "versions"
    versions.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=versions) as staging:
        staged = Path(staging) / "release"
        staged.mkdir()
        build(args.cache, staged)
        report = train(args.cache / "ratings.zip", staged)
        version = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f") + "-" + report["version"]
        staged.rename(versions / version)
        pointer = Path(staging) / "active-model.txt"
        pointer.write_text(version, encoding="ascii")
        pointer.replace(DATA / "active-model.txt")
