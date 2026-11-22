import base64
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deploy_gateway
import release
import runtime


class ReleaseTests(unittest.TestCase):
    def fixture(self, directory, registration="0", publication="0"):
        image = "ghcr.io/arhipvp/treffuno-backend@sha256:" + "a" * 64
        return {"services":{
            "backend":{"image":image, "environment":{"REGISTRATION_ENABLED":registration}},
            "frontend":{"image":image.replace("-backend@", "-frontend@"),
                        "environment":{"TREFFUNO_PUBLICATION":publication},
                        "volumes":[{"target":"/run/treffuno-legal", "source":str(directory)}]},
            "gateway":{"ports":[{"host_ip":"127.0.0.1"}]},
        }}

    def test_open_registration_requires_approved_texts_even_without_indexing(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(release, "model", return_value=self.fixture(directory, registration="1")):
                with self.assertRaises(SystemExit):
                    release.validate(directory / "release.env")
                for locale in ("de", "en"):
                    for route in ("legal", "privacy"):
                        (directory / f"{locale}-{route}.txt").write_text("Approved test content")
                self.assertEqual(set(release.validate(directory / "release.env")), {"backend","frontend"})

    def test_reject_published_database_ports_and_tag_only_images(self):
        with tempfile.TemporaryDirectory() as temporary:
            model = self.fixture(Path(temporary))
            model["services"]["db"] = {"ports":[{"host_ip":"0.0.0.0"}]}
            with patch.object(release, "model", return_value=model), self.assertRaises(SystemExit):
                release.validate("unused")
            model = self.fixture(Path(temporary))
            model["services"]["backend"]["image"] = "repo:latest"
            with patch.object(release, "model", return_value=model), self.assertRaises(SystemExit):
                release.validate("unused")

    def test_archive_must_match_github_blob_and_prevent_path_traversal(self):
        def archive(name, value):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w:gz") as output:
                entry = tarfile.TarInfo(name)
                entry.size = len(value)
                output.addfile(entry, io.BytesIO(value))
            return base64.b64encode(stream.getvalue()).decode()

        content = b"print('safe')\n"
        digest = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            deploy_gateway.unpack(archive("ops/release.py", content), directory, {"ops/release.py":digest})
            self.assertEqual((directory / "ops/release.py").read_bytes(), content)
            with self.assertRaises(ValueError):
                deploy_gateway.unpack(archive("ops/release.py", b"changed"), directory, {"ops/release.py":digest})
            with self.assertRaises(ValueError):
                deploy_gateway.unpack(archive("../escape", content), directory, {})

    def test_environment_and_receipt_do_not_expose_contents(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / "settings.env"
            path.write_text("# settings\nNAME='private value'\nDISABLED=0\n")
            self.assertEqual(runtime.read_env(path), {"NAME":"private value", "DISABLED":"0"})
            runtime.receipt(path, "test", {"status":"ok"})
            self.assertEqual(json.loads((directory / "test.json").read_text()), {"status":"ok"})


if __name__ == "__main__":
    unittest.main()
