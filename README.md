# Movify

Movify is a Flask movie recommendation app. The November 28, 2026 release contains 14,717 titles. Users can search the catalog, save a watchlist, rate movies from 1 to 10, and compare seven recommendation algorithms. Saving a rating automatically adds the movie to Watched.

## Run locally

From this directory on Windows with Python 3.11 or newer:

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

Open [Movify on localhost](http://127.0.0.1:5000). The bundled catalog and trained models work offline. Posters, trailers, and streaming offers use external services.

## Publish to your existing GitHub repository

If this folder already has the correct Git remote, review and commit your changes there. Otherwise use the separate-clone workflow below. Start from the project's existing GitHub repository so the update shares its commit history. In PowerShell, from the updated Movify folder:

```powershell
$source = (Get-Location).Path
git clone <YOUR-EXISTING-GITHUB-REPOSITORY-URL> ../movify-release
Set-Location ../movify-release
git switch -c movify-deployment
$files = @('.gitignore','README.md','requirements.txt','Procfile','app.py','auth.py','db.py','discovery.py','movie_media.py','web_filters.py','utilityFunctions.py','refresh_catalog.py','train_models.py')
foreach ($file in $files) { Copy-Item -LiteralPath (Join-Path $source $file) -Destination . -Force }
foreach ($dir in @('templates','static','tests','model/data','licenses')) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
Copy-Item "$source/templates/*.html" templates/ -Force
foreach ($dir in @('css','js','images')) {
    New-Item -ItemType Directory -Force -Path "static/$dir" | Out-Null
    Copy-Item "$source/static/$dir/*" "static/$dir/" -Force
}
Copy-Item "$source/tests/*.py" tests/ -Force
foreach ($file in @('movies.sqlite','catalog-extra.json.gz','discovery-model.npz','evaluation.json','experiments.jsonl','recommendation-vectors.npz')) {
    Copy-Item -LiteralPath (Join-Path $source "model/data/$file") -Destination model/data/ -Force
}
Copy-Item -LiteralPath "$source/licenses/MovieLens-README.txt" -Destination licenses/ -Force
git status --short
git ls-files -ci --exclude-standard
```

The copy list above packages the bundled release. For a later refresh, also copy the active pointer and its matching version directory together. If the clone already contains the retired second requirements file, remove it with `git rm --ignore-unmatch requirements-model.txt`. Inspect the ignored-but-tracked list from the last command. Use `git rm --cached -- <path>` for each previously tracked private file and `git rm -r --cached -- <directory>` for a tracked local environment. These commands preserve the local copies. Rotate credentials exposed in earlier commits; ignore rules only affect future additions.

```powershell
git add -A
git diff --cached --stat
git commit -m "Prepare Movify for deployment"
git push -u origin movify-deployment
```

On GitHub, open a pull request into your repository's default branch, review the changed files, and merge it. GitHub stores the source. Render runs the Flask service.

## Deploy on Render

1. In Render, select **New > Web Service**, connect GitHub, and grant access to the existing Movify repository. Select the branch containing the merged update.
2. Use the settings below. Keep **Root Directory** empty if `app.py` is at the repo root. If Movify lives in a subfolder, select that folder.
3. To retain accounts, ratings and watch history across restarts and deploys, select a paid web service and attach a persistent disk at `/var/data`. A free web service can demonstrate the app with temporary account data.
4. Add the environment variables below, then select **Deploy Web Service**. Keep a stable secret value across deploys. The optional SMTP and TMDB variables are described later in this README.
5. Open the generated HTTPS URL. Check `/discover` and `/evaluation`, then create an account, save a movie and confirm it remains in the library after a redeploy. Subsequent pushes to the linked branch deploy automatically when auto-deploy is enabled.

| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Build command | `pip install -r requirements.txt` |
| Start command | `gunicorn --workers 1 --threads 4 --bind 0.0.0.0:$PORT app:app` |
| Health check path | `/` |
| `MOVIFY_HTTPS` | `1` |
| `MOVIFY_SECRET_KEY` | A generated secret saved in Render's environment settings |
| `MOVIFY_DATABASE` | `/var/data/movify.sqlite` with the disk mounted. For a temporary demo, leave this variable unset. |

To generate a secret locally, run `python -c "import secrets; print(secrets.token_urlsafe(48))"` and paste the output into Render. The bundled models load at startup, so the build command only installs dependencies. [Render Flask guide](https://render.com/docs/deploy-flask) | [Persistent disks](https://render.com/docs/disks) | [GitHub integration](https://render.com/docs/git-provider)

## Accounts and recovery

New accounts receive a single-use recovery key on the first preferences screen. Save it privately. On **Forgot your password?**, enter your email, key, and new password. Resetting a password invalidates existing sessions. Signed-in users can replace their key under **For You → Edit preferences → Manage recovery key**.

For an existing user who has lost access and never received a key, the project administrator can verify their identity, then issue a replacement locally:

```powershell
.venv\Scripts\python.exe -m flask --app app auth issue-recovery-key user@example.org
```

Email OTP recovery is also available when `MOVIFY_SMTP_HOST` and `MOVIFY_MAIL_FROM` are configured. Additional mail settings are `MOVIFY_SMTP_USER`, `MOVIFY_SMTP_PASSWORD`, `MOVIFY_SMTP_PORT` and `MOVIFY_SMTP_SSL`. The default is implicit TLS on 465. Set SSL to 0 for STARTTLS on 587.

The private application database defaults to `instance/movify.sqlite`. `MOVIFY_DATABASE` overrides its path. A hosted instance needs a persistent writable volume, HTTPS, `MOVIFY_HTTPS=1`, and a random `MOVIFY_SECRET_KEY`. For legacy accounts, run `flask --app app import-legacy-users PATH-TO-OLD-USERS.sqlite` inside the virtual environment. Keep all private databases outside submissions.

## Discovery and recommendations

**Discover** supports partial or misspelled titles, cast and director search, genre inclusion/exclusion, year, decade, language, country, TMDB and IMDb thresholds, TMDB vote count, runtime, and sorting. Click a person on a movie page for their filmography. Movie detail and watch pages use `MOVIFY_TMDB_TOKEN` for optional regional TMDB certification, trailer, and JustWatch provider enrichment. The initial region is India. When the API is unavailable the watch page links to TMDB. Some records have incomplete metadata.

**For You** lets you choose how to find movies, how many to show, and how much variety you want. You can describe the movie you want in a short prompt. The API also accepts up to five seed titles. It excludes watched, rated, dismissed, and seed movies. Dismissed titles also penalize semantically similar movies. The novelty control favors less-voted titles and penalizes similarity between successive picks. Match percentages are bounded ranking scores, not estimated probabilities.

| Mode | Method |
|---|---|
| Popularity | Blends a vote-count-adjusted TMDB rating with popularity and the current CineMeta trending order. |
| Content | Cosine similarity in a 96-dimensional latent semantic analysis space trained on TF-IDF title, plot, keywords, genres, cast and director. Movie seeds and plot prompts share this space. Onboarding captures preferred genres and cast. Previously saved language preferences are also supported. |
| User collaborative | Up to 30 cosine-nearest MovieLens rating profiles contribute a weighted average, regularized toward each film's mean. |
| Item collaborative | Cosine similarity between the audience vectors for movies rated four stars or higher. |
| Matrix factorization | Truncated SVD of baseline-centered ratings. Ridge regression folds a new user's ratings into the learned factors. |
| Neural | A tanh denoising autoencoder reconstructs masked observed ratings. |
| Hybrid | Weighted blend of personalized content, catalog popularity, and user-neighbor scores when available. The page identifies a popularity fallback. |

**Evaluation** reports the neural model's held-out results. Each user's latest 20% of linked ratings is reserved before training. RMSE and MAE use all held-out ratings. Ranking metrics average over users with at least one relevant held-out movie (4 stars or higher). Precision, recall, MAP, NDCG and semantic diversity are calculated at 10. The page shows coverage of both the collaborative candidate set and the entire catalog. Serving models are refitted after measurement.

## Data sources and refresh

The curated catalog includes the original TMDB 5K IDs, the highest-voted eligible films in a public TMDB/IMDb metadata snapshot, a recent-release selection, and TMDB-ID-linked movies from the CineMeta trending feed. Provider availability and metadata coverage differ by region and movie. The retrieval date describes the snapshot; individual source fields have their own update schedules.

Sources: [metadata snapshot](https://huggingface.co/datasets/Joohnnn/TMDB-IMDB-Movies-Dataset), [CineMeta feed](https://v3-cinemeta.strem.io/catalog/movie/top.json), [MovieLens latest-small](https://grouplens.org/datasets/movielens/latest/), and [TMDB provider endpoint](https://developer.themoviedb.org/reference/movie-watch-providers). MovieLens ratings are historical audience data. See the included `licenses/MovieLens-README.txt` for terms and attribution.

To download a new snapshot and retrain all models:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe refresh_catalog.py "$env:TEMP\movify-sources" --download
```

This prepares a complete release under `model/data/versions/` and switches the active pointer only after training succeeds. Restart Flask to load it. Each release includes its source refresh date, version, metrics, and experiment record. The initial release is bundled in `model/data/`. The original notebooks and count-vector artifacts document the earlier prototype.

## API and activity data

- `GET /api/titles?q=incepton` returns title suggestions and stable TMDB IDs.
- `GET /api/recommendations?mode=hybrid&seed=19995&seed=27205&k=5&diversity=30` returns scored, explained picks and the serving model version. Add `prompt` for plot-text input. Authenticated requests also use the current user's history.
- Signed-in movie views, ratings, watchlist changes, dismissals and watched changes are recorded with the model version in the private SQLite `activity` table. Refresh training uses public MovieLens data; private activity stays local.

## Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Cleanup guide

| Files | What uses them |
|---|---|
| `__pycache__/`, `.ruff_cache/`, notebook checkpoints | Generated caches. Safe to delete. |
| `.venv/` | Re-creatable local Python environment. Removing it requires reinstalling requirements before the next local run. |
| `model/data/vectors.ann`, the `choice.sqlite` and `popular.sqlite` copies under both model folders | Earlier recommendation implementation. Safe to remove for the current web app, tests and refresh workflow. |
| `annoySearch.py`, both original notebooks, `model/*.sqlite`, pickle files and the two original TMDB 5K CSVs | Historical experiments or their inputs. Archive together if you want to reproduce the original college prototype. |
| Original PDFs and DOCX files under `documents/` | College submission material. Excluded from Git and retained locally. Keep `MovieLens-README.txt` with the release for attribution and dataset terms. |
| `model/data/recommendation-vectors.npz` | The legacy-vector regression test still reads it. Keep it when running the current tests. |
| `model/data/experiments.jsonl` | Training history. Keep for experiment records. |
| `instance/movify.sqlite`, `model/data/users.sqlite` | Private current and legacy accounts. Back up privately before any removal. |

Keep `model/data/movies.sqlite`, `catalog-extra.json.gz`, `discovery-model.npz`, and `evaluation.json` for the bundled service. The similarly named `model/movies.sqlite` belongs to the older pipeline.
