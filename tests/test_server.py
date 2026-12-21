"""Running Budget on a server: sign-in, API keys, and encrypting secrets with a key file."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from budget import db as dbm, plaid, secrets  # noqa: E402
from budget.app import create_app  # noqa: E402

H = {"X-Requested-With": "budget"}


class TestSignIn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.sqlite")

    def tearDown(self):
        self.tmp.cleanup()

    def test_on_your_own_computer_nothing_changes(self):
        c = create_app(self.db).test_client()
        self.assertEqual(c.get("/api/meta").status_code, 200)
        self.assertEqual(c.post("/api/backup", json={}).status_code, 200)        # no header needed either
        self.assertFalse(c.get("/api/login/status").json["needed"])

    def test_server_asks_for_a_password_then_needs_it(self):
        c = create_app(self.db, require_login=True).test_client()
        self.assertEqual(c.get("/api/meta").status_code, 401)
        self.assertTrue(c.get("/api/login/status").json["setup"])
        self.assertEqual(c.post("/api/login", json={"password": "short"}, headers=H).status_code, 400)
        self.assertEqual(c.post("/api/login", json={"password": "a long password"}, headers=H).status_code, 200)
        self.assertEqual(c.get("/api/meta").status_code, 200)
        # changes need the header (CSRF)
        self.assertEqual(c.post("/api/backup", json={}).status_code, 400)
        self.assertEqual(c.post("/api/backup", json={}, headers=H).status_code, 200)
        c.post("/api/logout", json={}, headers=H)
        self.assertEqual(c.get("/api/meta").status_code, 401)
        other = create_app(self.db, require_login=True).test_client()
        self.assertEqual(other.post("/api/login", json={"password": "a guess"}, headers=H).status_code, 401)
        self.assertEqual(other.post("/api/login", json={"password": "a long password"}, headers=H).status_code, 200)

    def test_wrong_passwords_are_throttled(self):
        c = create_app(self.db, require_login=True).test_client()
        c.post("/api/login", json={"password": "a long password"}, headers=H)
        for _ in range(10):
            c.post("/api/login", json={"password": "nope nope"}, headers=H)
        self.assertEqual(c.post("/api/login", json={"password": "a long password"}, headers=H).status_code, 429)

    def test_a_program_uses_an_api_key(self):
        app = create_app(self.db, require_login=True)
        c = app.test_client()
        c.post("/api/login", json={"password": "a long password"}, headers=H)
        made = c.post("/api/keys", json={"name": "Jarvis"}, headers=H).json
        self.assertTrue(made["key"].startswith("bk_"))
        prog = app.test_client()
        auth = {"Authorization": "Bearer " + made["key"]}
        self.assertEqual(prog.get("/api/meta", headers=auth).status_code, 200)
        self.assertEqual(prog.post("/api/backup", json={}, headers=auth).status_code, 200)   # no header needed
        self.assertEqual(prog.get("/api/meta", headers={"Authorization": "Bearer bk_nope"}).status_code, 401)
        # a key can't make keys, change the password or wipe
        self.assertEqual(prog.post("/api/keys", json={"name": "x"}, headers=auth).status_code, 403)
        self.assertEqual(prog.post("/api/wipe", json={"confirm": "DELETE"}, headers=auth).status_code, 403)
        self.assertEqual(prog.post("/api/login/password", json={"password": "hijacked!!"}, headers=auth).status_code, 403)
        keys = c.get("/api/keys").json["keys"]
        self.assertEqual(keys[0]["name"], "Jarvis")
        self.assertTrue(keys[0]["last_used_at"])
        self.assertNotIn("key", keys[0])
        con = dbm.connect(self.db)
        self.assertNotIn(made["key"], [r[0] for r in con.execute("SELECT key_hash FROM api_keys")])
        con.close()
        c.delete(f"/api/keys/{made['id']}", headers=H)
        self.assertEqual(prog.get("/api/meta", headers=auth).status_code, 401)


class TestServerSecrets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.sqlite")

    def tearDown(self):
        secrets._fernet = None
        self.tmp.cleanup()

    def test_secrets_moved_from_windows_are_encrypted_with_the_servers_key(self):
        # what --copy-for-server leaves: readable values
        dbm.init_db(self.db)
        con = dbm.connect(self.db)
        with con:
            con.execute("INSERT INTO settings(key, value) VALUES ('plaid_secret', ?)", (secrets.seal_plain("s3cret"),))
            con.execute("INSERT INTO plaid_items(item_id, access_token) VALUES ('item', ?)", (secrets.seal_plain("access-tok"),))
        con.close()
        key = Path(self.tmp.name) / "secret.key"
        secrets.use_key_file(key)
        self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
        create_app(self.db)                                     # start-up encrypts them
        con = dbm.connect(self.db)
        stored = con.execute("SELECT value FROM settings WHERE key = 'plaid_secret'").fetchone()[0]
        tok = con.execute("SELECT access_token FROM plaid_items").fetchone()[0]
        con.close()
        self.assertTrue(stored.startswith("fernet:") and tok.startswith("fernet:"))
        self.assertNotIn("s3cret", stored)
        self.assertEqual(secrets.unseal(stored), "s3cret")
        self.assertEqual(secrets.unseal(tok), "access-tok")
        # a restart with the same key file reads them; another key file can't
        secrets.use_key_file(key)
        self.assertEqual(secrets.unseal(stored), "s3cret")
        secrets.use_key_file(Path(self.tmp.name) / "other.key")
        with self.assertRaises(OSError):
            secrets.unseal(stored)

    def test_copy_for_server_unlocks_only_the_copy(self):
        secrets.use_key_file(Path(self.tmp.name) / "secret.key")   # stands in for Windows' encryption
        dbm.init_db(self.db)
        con = dbm.connect(self.db)
        with con:
            con.execute("INSERT INTO plaid_items(item_id, access_token) VALUES ('item', ?)", (secrets.seal("access-tok"),))
        out = dbm.connect(os.path.join(self.tmp.name, "copy.sqlite"))
        con.backup(out)
        self.assertEqual(plaid.unlock_all(out), 1)
        copied = out.execute("SELECT access_token FROM plaid_items").fetchone()[0]
        original = con.execute("SELECT access_token FROM plaid_items").fetchone()[0]
        out.close()
        con.close()
        self.assertTrue(copied.startswith("plain:"))
        self.assertTrue(original.startswith("fernet:"))
        secrets._fernet = None
        self.assertEqual(secrets.unseal(copied), "access-tok")


if __name__ == "__main__":
    unittest.main()
