# Movify

**Discover movies, build a watchlist, and see how different recommendation models rank your next watch.**

Movify is a full-stack Flask project built for a college finals submission. It combines a bundled catalog of **14,717 movies** with seven recommendation methods, personal watch history, and an offline evaluation dashboard.

[Try the live demo](https://movify-ufed.onrender.com) · [Explore the catalog](https://movify-ufed.onrender.com/discover) · [View model evaluation](https://movify-ufed.onrender.com/evaluation)

## What you can do

| Feature | What it does |
| --- | --- |
| **Discover** | Browse trending titles or search by movie, actor, or director. Title suggestions handle partial names and typos. Filter by genre, mood, year, decade, language, country, rating, vote count, or runtime. |
| **Explore a movie** | See its synopsis, cast, director, ratings, and similar movies with cosine similarity scores. Open cast and director filmographies, watch available trailers, and check regional streaming options. |
| **Get personal recommendations** | Choose favorite genres and cast members, describe what you feel like watching, and adjust how many recommendations you see and how varied they are. See why movies were picked, including rows like **Because you watched** and **Hidden gems**. |
| **Manage your library** | Save movies to a watchlist, mark them watched, or dismiss them. Rating a movie from **1 to 10** automatically adds it to **Watched**. Watched, rated, and dismissed movies are excluded from your personal picks. |
| **Recover your account** | Save the single-use recovery key shown during signup. Use it from the sign-in page to reset your password without email. Email recovery is available when SMTP is configured. |

## How recommendations work

The **For You** page offers seven ranking methods. Popularity gives new accounts a starting point, while preferences and ratings personalize the results over time.

| Method | How it ranks movies |
| --- | --- |
| **Popularity** | Blends catalog popularity, vote-adjusted TMDB ratings, and trending rank. |
| **Content-based** | Compares TF-IDF movie metadata projected into a 96-dimensional semantic space. |
| **User collaborative** | Finds similar MovieLens rating profiles and weighs their ratings. |
| **Item collaborative** | Finds movies that audiences tend to rate highly together. |
| **Matrix factorization** | Uses truncated SVD to learn patterns in audience ratings. |
| **Neural** | Uses a denoising autoencoder to predict ratings from partial viewing profiles. |
| **Hybrid** | Blends content, popularity, and user-neighbor signals when available. |

The **Evaluation** dashboard shows how the neural model performed on **19,339 held-out MovieLens ratings**. It reports rating error, ranking quality at 10, catalog coverage, and diversity. Personal rankings use your library activity. Offline training uses public MovieLens data.

## Built with

- **Web** — Flask, Jinja, HTML, CSS, and JavaScript. Gunicorn serves the live app on Render.
- **Data and ML** — SQLite, NumPy, scikit-learn, and RapidFuzz. The catalog and trained model artifacts ship with the repository.
- **Accounts** — Password hashing, session cookies, CSRF protection, and rate limits on account actions.
- **API** — Use `GET /api/titles?q=incepton` for title suggestions or `GET /api/recommendations?mode=hybrid&seed=19995&k=5` for scored recommendations with explanations.

## Run locally

With Python 3.11 or newer, run these commands from the repository root in PowerShell:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

Open [Movify on localhost](http://127.0.0.1:5000). The bundled catalog and models work offline. Posters, trailers, and streaming links depend on external services. To run the tests, use `.venv\Scripts\python.exe -m unittest discover -s tests -v`.

<details>
<summary>Deployment and model refresh</summary>

For a Render Python web service, build with `pip install -r requirements.txt`, start with `gunicorn app:app`, and use `/` as the health-check path. Set `MOVIFY_HTTPS=1` and a strong, stable `MOVIFY_SECRET_KEY` in Render. The free demo uses temporary SQLite storage. To retain accounts across restarts, mount a persistent disk at `/var/data` and set `MOVIFY_DATABASE=/var/data/movify.sqlite`.

Set `MOVIFY_TMDB_TOKEN` for regional streaming data and configure `MOVIFY_SMTP_HOST` and `MOVIFY_MAIL_FROM` to enable email recovery. SMTP credentials, port, and TLS mode can also be configured through environment variables.

To download the source data and build a new catalog and model release:

```powershell
.venv\Scripts\python.exe refresh_catalog.py "$env:TEMP\movify-sources" --download
```

</details>

## Data and attribution

The project uses [TMDB movie metadata](https://huggingface.co/datasets/Joohnnn/TMDB-IMDB-Movies-Dataset), [CineMeta trending data](https://v3-cinemeta.strem.io/catalog/movie/top.json), and [MovieLens ratings](https://grouplens.org/datasets/movielens/latest/). Regional streaming offers come from TMDB and JustWatch when available. See the [MovieLens attribution and terms](licenses/MovieLens-README.txt).
