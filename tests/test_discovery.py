import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from discovery import MODES
from movie_media import _fetch


class DiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.app = create_app(
            {
                "DATABASE": Path(cls.temp.name) / "accounts.sqlite",
                "TESTING": True,
                "SMTP_HOST": "",
                "MAIL_FROM": "",
                "SECRET_KEY": "test-key",
            }
        )
        cls.catalog = cls.app.extensions["catalog"]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.client = self.app.test_client()

    def submit(self, page, action, data):
        html = self.client.get(page).get_data(as_text=True)
        token = re.search(r'name="_csrf" value="([^"]+)"', html)[1]
        return self.client.post(action, data={**data, "_csrf": token})

    def test_recovery_without_email_and_one_time_use(self):
        email = "key-owner@example.invalid"
        signup = self.submit("/signup", "/signup", {"email": email, "password": "first-password"})
        page = self.client.get(signup.location).get_data(as_text=True)
        key = re.search(r'<code class="recovery-code">([a-f0-9]{32})</code>', page)[1]
        self.assertNotIn(key, self.client.get("/choices").get_data(as_text=True))
        self.submit("/choices", "/logout", {})
        payload = {"email": email, "key": key, "password": "updated-password", "method": "backup"}
        self.assertEqual(self.submit("/forgot", "/forgot", payload).status_code, 302)
        self.assertEqual(self.submit("/forgot", "/forgot", payload).status_code, 400)
        self.assertEqual(
            self.submit("/signin", "/signin", {"email": email, "password": "updated-password"}).status_code,
            302,
        )

    def test_all_model_modes_on_real_audience_data(self):
        rankings = set()
        for mode in MODES:
            response = self.client.get(
                "/api/recommendations", query_string={"mode": mode, "seed": ["19995", "27205"], "k": 5}
            )
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(data["fallback"], "")
            items = [m["id"] for m in data["movies"]]
            self.assertEqual(len(set(items)), 5)
            self.assertFalse({19995, 27205}.intersection(items))
            rankings.add(tuple(items))
        self.assertGreaterEqual(len(rankings), 6)
        self.assertEqual(self.client.get("/api/recommendations?k=100").status_code, 400)
        self.assertIn("Popularity", self.client.get("/api/recommendations?mode=user").get_json()["fallback"])
        self.assertEqual(self.client.get("/evaluation").status_code, 200)

    def test_search_filters_and_filmography(self):
        suggestions = self.client.get("/api/titles?q=Incepton").get_json()
        self.assertIn(27205, [m["id"] for m in suggestions])
        response = self.client.get(
            "/discover",
            query_string={
                "genre": "Thriller",
                "language": "ko",
                "min_rating": "6",
                "min_votes": 50,
                "exclude": "Animation",
            },
        )
        ids = re.findall(r'href="/movie/id/(\d+)"', response.get_data(as_text=True))
        self.assertGreater(len(ids), 0)
        for mid in ids:
            m = self.catalog.movies[int(mid)]
            self.assertTrue(
                m.language == "ko" and m.rating >= 6 and m.votes >= 50 and "Animation" not in m.genres
            )
        self.assertIn(b"Inception", self.client.get("/person/Christopher%20Nolan").data)

    def test_provider_fallback_and_simulated_region(self):
        _fetch.cache_clear()
        with patch.dict(os.environ, {"MOVIFY_TMDB_TOKEN": ""}):
            page = self.client.get("/watch/id/19995?region=IN")
            self.assertIn(b"Check streaming options", page.data)
            self.assertNotIn(b'class="provider"', page.data)
        _fetch.cache_clear()
        payload = {
            "watch/providers": {"results": {"IN": {"flatrate": [{"provider_name": "Demo Stream"}]}}},
            "release_dates": {"results": [{"iso_3166_1": "IN", "release_dates": [{"certification": "U/A"}]}]},
        }
        with (
            patch.dict(os.environ, {"MOVIFY_TMDB_TOKEN": "test-only"}),
            patch("movie_media.urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as fetch,
        ):
            self.assertIn(b"Demo Stream", self.client.get("/watch/id/19995?region=IN").data)
            self.assertIn(b"U/A", self.client.get("/movie/id/19995?region=IN").data)
            self.assertEqual(fetch.call_count, 1)
        _fetch.cache_clear()
