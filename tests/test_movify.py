import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import check_password_hash

from app import create_app
from db import connect


class MovifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.database = Path(cls.folder.name) / "test.sqlite"
        cls.app = create_app({
            "DATABASE": cls.database, "SECRET_KEY": "test-secret", "TESTING": True,
            "SMTP_HOST": "mail.example.invalid", "MAIL_FROM": "movify@example.invalid",
        })

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def setUp(self):
        self.client = self.app.test_client()
        with closing(connect(self.database)) as db, db:
            db.execute("DELETE FROM rate_limits")
            db.execute("DELETE FROM users")

    def submit(self, path, form, client=None, token_page=None):
        browser = client or self.client
        source = browser.get(token_page or path).get_data(as_text=True)
        token = re.search(r'name="_csrf" value="([^"]+)"', source)[1]
        return browser.post(path, data={**form, "_csrf": token})

    def signup(self, email="moviegoer@example.invalid", client=None):
        response = self.submit("/signup", {"email": email, "password": "demo-password"}, client)
        self.assertTrue(response.location.endswith("/choices"))

    def test_signup_and_sparse_preferences(self):
        self.signup()
        response = self.submit("/choices", {
            "genres": ["Fantasy", "Animation", "Foreign"],
            "cast": ["Morgan Freeman", "Denzel Washington", "Tom Cruise", "Harrison Ford", "Julianne Moore"],
        })
        self.assertTrue(response.location.endswith("/recommendations"))
        self.assertIn(b"For You", self.client.get(response.location).data)
        with closing(connect(self.database)) as db:
            user = db.execute("SELECT password_hash FROM users").fetchone()
        self.assertTrue(check_password_hash(user["password_hash"], "demo-password"))
        self.assertNotEqual(user["password_hash"], "demo-password")
        self.assertEqual(self.client.post("/logout").status_code, 400)
        self.assertEqual(self.submit("/logout", {}, token_page="/recommendations").status_code, 302)
        self.assertTrue(self.client.get("/library").location.endswith("/signin"))

    def test_stable_movie_ids_and_discovery(self):
        catalog = self.app.extensions["catalog"]
        movie = catalog.movies[10782]
        self.assertEqual(movie.title, "Basic")
        self.assertEqual((catalog.movies[1255].title, catalog.movies[1255].year), ("The Host", "2006"))
        ids, positions, _vectors = catalog.vector_index
        self.assertEqual(ids[positions[10782]], 10782)
        self.assertEqual(len(catalog.similar(movie)), 6)
        self.assertNotIn(10782, [item.id for item in catalog.similar(movie)])
        self.assertIn(b"Basic", self.client.get("/movie/id/10782").data)
        self.assertTrue(self.client.get("/movie/Face/Off").location.endswith("/movie/id/754"))
        self.assertEqual(self.client.get("/movie/id/999999999").status_code, 404)
        self.assertIn(b"Face/Off", self.client.get("/discover", query_string={"q": "Face/Off"}).data)
        year_picks = self.client.get("/getByYear?year=2016").get_json()["movies"]
        self.assertEqual(len(year_picks), 6)
        self.assertTrue(all(catalog.movies[pick["id"]].year == "2016" for pick in year_picks))
        self.assertEqual(self.client.get("/getByGenre").status_code, 400)
        self.assertIn(b"Lighthearted", self.client.get("/discover?mood=lighthearted").data)
        self.assertIn(b"youtube-nocookie.com", self.client.get("/watch/id/19995").data)

    def test_library_is_private_and_ratings_inform_recommendations(self):
        self.signup()
        for field, value in [("saved", 1), ("rating", 9)]:
            response = self.submit("/library/19995", {"field": field, "value": value}, token_page="/movie/id/19995")
            self.assertEqual(response.status_code, 303)
        for tab in ("watchlist", "watched", "rated"):
            self.assertIn(b"Avatar", self.client.get(f"/library?tab={tab}").data)
        self.assertIn(b"Similar to films you rated highly", self.client.get("/recommendations").data)
        other = self.app.test_client()
        self.signup("other@example.invalid", other)
        self.assertNotIn(b"Avatar", other.get("/library?tab=rated").data)
        self.submit("/library/19995", {"field": "rating", "value": 0}, token_page="/movie/id/19995")
        self.assertNotIn(b"Avatar", self.client.get("/library?tab=rated").data)

    def test_password_reset_uses_one_time_email_code_and_invalidates_sessions(self):
        self.signup()
        recovery = self.app.test_client()
        with patch("auth.deliver_reset") as send:
            response = self.submit("/forgot", {"email": "moviegoer@example.invalid"}, recovery)
            self.assertTrue(response.location.endswith("/reset"))
            code = send.call_args.args[1]
        self.assertEqual(self.submit("/reset", {"code": "abcdef", "password": "new-demo-password"}, recovery).status_code, 400)
        response = self.submit("/reset", {"code": code, "password": "new-demo-password"}, recovery)
        self.assertTrue(response.location.endswith("/signin"))
        self.assertTrue(self.client.get("/library").location.endswith("/signin"))
        self.assertEqual(self.submit("/reset", {"code": code, "password": "other-demo-password"}, recovery).status_code, 400)
        response = self.submit("/signin", {"email": "moviegoer@example.invalid", "password": "new-demo-password"}, recovery)
        self.assertTrue(response.location.endswith("/recommendations"))

    def test_legacy_import_hashes_passwords_and_preserves_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "legacy.sqlite"
            with closing(connect(source)) as db, db:
                db.execute("CREATE TABLE users (id, email, password, selected_genres, selected_cast)")
                db.execute("INSERT INTO users VALUES (1, ?, ?, ?, ?)",
                           ("Legacy@Example.invalid", "legacy-password", "Action$Drama", ""))
            result = self.app.test_cli_runner().invoke(args=["import-legacy-users", str(source)])
            self.assertEqual(result.exit_code, 0, repr(result.exception))
        with closing(connect(self.database)) as db:
            user = db.execute("SELECT email, password_hash, genres FROM users").fetchone()
        self.assertEqual(user["email"], "legacy@example.invalid")
        self.assertTrue(check_password_hash(user["password_hash"], "legacy-password"))
        self.assertEqual(user["genres"], '["Action", "Drama"]')


if __name__ == "__main__":
    unittest.main()
