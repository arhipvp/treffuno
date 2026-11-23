import base64
import contextlib
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deploy_gateway
import release
import runtime


class ReleaseTests(unittest.TestCase):
    def test_cached_reapply_preserves_the_distinct_previous_release_without_registry_access(self):
        sha = "a" * 40
        images = {"backend":"backend@sha256:" + "b" * 64, "frontend":"frontend@sha256:" + "c" * 64}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "release.env"
            path.write_text("CLOSED=1\n")
            old = {"sha":"d" * 40, "images":images}
            runtime.write_json(path.parent / "previous-release.json", old)
            runtime.write_json(path.parent / "release.json", {"sha":sha, "images":images})
            with patch.object(release, "resolve_configuration", return_value=(images, "closed")), \
                 patch.object(release, "compose") as compose, \
                 patch.object(release, "run", return_value=SimpleNamespace(stdout=sha)), \
                 patch.object(release, "urlopen", return_value=contextlib.nullcontext(SimpleNamespace(status=200))):
                release.apply(path, 18091, sha, migrate=False, cached=True, locked=True)
            self.assertFalse(any(call.args[1] == "pull" for call in compose.call_args_list))
            self.assertFalse(any("migrate" in call.args for call in compose.call_args_list))
            self.assertEqual(json.loads((path.parent / "previous-release.json").read_text()), old)

    def test_runtime_digests_must_match_the_same_ci_artifact(self):
        sha = "a" * 40
        images = {"backend":"ghcr.io/arhipvp/treffuno-backend@sha256:" + "b" * 64}
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr("release-manifest.json", json.dumps({"sha":sha,"images":images}))
        deploy_gateway.verify_manifest(raw.getvalue(), sha, images)
        with self.assertRaises(ValueError):
            deploy_gateway.verify_manifest(raw.getvalue(), "c" * 40, images)
        with self.assertRaises(ValueError):
            deploy_gateway.verify_manifest(raw.getvalue(), sha, {"backend":"forged-digest"})

    def fixture(self, directory, registration="0", publication="0", profile="closed"):
        image = "ghcr.io/arhipvp/treffuno-backend@sha256:" + "a" * 64
        suffix = "-live" if profile == "live" else ""
        return {"services":{
            "backend":{"image":image, "environment":{"REGISTRATION_ENABLED":registration}},
            "frontend":{"image":image.replace("-backend@", "-frontend@"),
                        "environment":{"TREFFUNO_PUBLICATION":publication},
                        "volumes":[{"target":"/run/treffuno-legal", "source":str(directory)}]},
            "gateway":{"ports":[{"host_ip":"127.0.0.1"}]},
        }, "volumes":{name:{"name":f"treffuno-production{suffix}_{name}"} for name in release.DATA_VOLUMES}}

    def test_open_registration_requires_approved_texts_even_without_indexing(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(release, "model", return_value=self.fixture(directory, registration="1", profile="live")):
                with self.assertRaisesRegex(SystemExit, "Approved document missing"):
                    release.validate(directory / "release.env")
                for locale in ("de", "en"):
                    for route in ("legal", "privacy"):
                        (directory / f"{locale}-{route}.txt").write_text("Approved test content")
                self.assertEqual(set(release.validate(directory / "release.env")), {"backend","frontend"})
                (directory / "en-privacy.txt").write_text("DRAFT - DO NOT PUBLISH")
                with self.assertRaisesRegex(SystemExit, "Approved document missing: en-privacy.txt"):
                    release.validate(directory / "release.env")

    def test_publication_and_registration_reject_closed_or_mixed_data_volumes(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for flag in ("registration", "publication"):
                model = self.fixture(directory, **{flag:"1"})
                with patch.object(release, "model", return_value=model):
                    with self.assertRaisesRegex(SystemExit, "live data profile"):
                        release.validate("unused")
            model = self.fixture(directory, profile="live")
            model["volumes"]["postgres-data"]["name"] = "treffuno-production_postgres-data"
            with patch.object(release, "model", return_value=model):
                with self.assertRaisesRegex(SystemExit, "same supported profile"):
                    release.validate("unused")

    def test_active_live_release_rejects_closed_profile_before_any_docker_action(self):
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            runtime.write_json(directory / "release.json", {"sha":sha, "images":{}, "data_profile":"live"})
            with patch.object(release, "model", return_value=self.fixture(directory)), \
                 patch.object(release, "compose") as compose:
                with self.assertRaisesRegex(SystemExit, "cannot switch back"):
                    release.apply(directory / "release.env", 18091, sha, locked=True)
                compose.assert_not_called()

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
