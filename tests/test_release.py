"""The public archive is made only from vetted files, never from a directory walk."""

import hashlib
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.release import asset_hashes, export, public_paths, validate


class PublicSource(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def write(self, relative, data=b"example"):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def test_blocked_even_if_tracked(self):
        for path in [
            ".local/settings.py",
            "research/radeon/worker.py",
            "tmp/AUDIO.CPP.cpp",
            "tmp/renamed-source.cpp",
            "tests/test_ordered.py",
            "research/local/speech_pc.py",
            "research/local/compare_asr.py",
            "sample.patch",
            "recordings/example.py",
            "secrets/api.py",
            "cache.sqlite3",
            ".env.preview.py",
            "voice.wav",
            "model.gguf",
            "private.zip",
            "line-voice/settings.json",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.write(path)
                validate(self.root, path, {})

    def test_content_checks_do_not_echo_secret(self):
        secret = b"sk-" + b"X" * 36
        for name, data in [
            ("secrets/.env.example", b"DEEPSEEK_API_KEY=oops"),
            ("copied.py", b"key = '" + secret + b"'"),
            ("renamed.txt", b"--- a/old\n+++ b/new\n"),
            ("binary.txt", b"a\0b"),
            ("preview.html", b"data:" + b"audio/mpeg;base64,AAAA"),
            ("preview.js", b"data:" + b"VIDEO/mp4;base64,AAAA"),
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError) as error:
                self.write(name, data)
                validate(self.root, name, {})
            self.assertNotIn(secret.decode(), str(error.exception))

    def test_hashes_cannot_authorize_audio_or_fonts(self):
        for name in (
            "call_my_agent/web/mia.mp3",
            "reference.WaV",
            "clip.flac",
            "sound.mp4",
            "call_my_agent/web/test.woff2",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Disallowed asset"):
                path = self.write(name)
                validate(self.root, name, {name: hashlib.sha256(path.read_bytes()).hexdigest()})
        name = "docs/phone.jpg"
        with self.assertRaisesRegex(ValueError, "Unexpected asset"):
            path = self.write(name, b"RIFF test")
            validate(self.root, name, {name: hashlib.sha256(path.read_bytes()).hexdigest()})

    def test_public_assets_must_match_the_reviewed_bytes(self):
        name = "docs/phone.jpg"
        path = self.write(name, b"\xff\xd8\xff example")
        hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest()}
        self.assertEqual(validate(self.root, name, hashes)[0], b"\xff\xd8\xff example")
        path.write_bytes(b"\xff\xd8\xff changed")
        with self.assertRaisesRegex(ValueError, "Bundled asset has changed"):
            validate(self.root, name, hashes)
        for name, digest in asset_hashes().items():
            data, _ = validate(Path(__file__).resolve().parents[1], name, asset_hashes())
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest, name)

    @unittest.skipUnless(shutil.which("git"), "Git needed only for source export")
    def test_local_assets_are_ignored_including_previous_examples(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, text=True)

        git("init", "-q")
        git("config", "core.ignoreCase", "false")
        for name in (".gitignore", ".gitattributes"):
            shutil.copyfile(Path(__file__).resolve().parents[1] / name, self.root / name)
        private = [
            "call_my_agent/web/onest-latin.woff2",
            "fonts/EXTRA.WOFF2",
            "assets/face.TtF",
            "research/agent-ru.mp3",
            "call_my_agent/web/mia.mp3",
            "call_my_agent/speech/voices/anya.wav",
            "new.Mp3",
            "synthesis/answer.WAV",
            "temp/clip.m4a",
            "ref.OPUS",
            "sample.Flac",
            "demo.webm",
            "profile.npz",
        ]
        for name in private:
            self.write(name)
            self.assertEqual(
                git("check-attr", "export-ignore", "--", name).strip(),
                f"{name}: export-ignore: set",
            )
        self.assertEqual(public_paths(self.root), [".gitattributes", ".gitignore"])
        git("add", "--force", *private)
        with self.assertRaisesRegex(ValueError, "Ignored"):
            public_paths(self.root)

    def test_symlinks_are_never_followed(self):
        link = self.root / "alias.py"
        link.symlink_to(self.write("secret.txt"))
        with self.assertRaises(ValueError):
            validate(self.root, link.name, {})

    @unittest.skipUnless(shutil.which("git"), "Git needed only for source export")
    def test_local_git_index_and_untracked_files(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

        git("init", "-q")
        self.write(".gitignore", b"hidden/\n")
        self.write("hidden/private.py")
        readme = self.write("README.md")
        git("add", "README.md")
        self.assertEqual(public_paths(self.root), [".gitignore", "README.md"])
        readme.write_bytes(b"another version")
        with self.assertRaises(ValueError):
            public_paths(self.root)
        git("add", "README.md")
        git("add", "--force", "hidden/private.py")
        with self.assertRaises(ValueError):
            public_paths(self.root)

    def test_zip_is_reproducible_preserves_permissions_and_refuses_overwrite(self):
        files = {"pyproject.toml": (b'[project]\nversion = "0.0.1"', 0o644), "cma": (b"ok", 0o755)}
        first, second = self.root / "one.zip", self.root / "two.zip"
        export(files, first)
        export(files, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with self.assertRaises(FileExistsError):
            export(files, first)
        with zipfile.ZipFile(first) as archive:
            entry = archive.getinfo("call-my-agent-0.0.1/cma")
            self.assertEqual(entry.external_attr >> 16 & 0o777, 0o755)
            self.assertEqual(archive.read(entry), b"ok")
            self.assertEqual(len(archive.namelist()), len(files))
