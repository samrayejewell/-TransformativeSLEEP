import argparse
import contextlib
import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


SPEC = importlib.util.spec_from_file_location(
    "youtube_release", Path(__file__).resolve().parents[1] / "production" / "youtube_release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.video = root / "video.mp4"
        self.thumbnail = root / "thumbnail.png"
        self.video.write_bytes(b"fake video")
        self.thumbnail.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        self.args = argparse.Namespace(
            video=str(self.video), thumbnail=str(self.thumbnail),
            video_sha256=digest(self.video), thumbnail_sha256=digest(self.thumbnail),
            channel="approved", release_id="release-1", state_dir=str(root),
            title="title", description="description", made_for_kids="no", action="stage",
            visibility="unlisted", poll_attempts=1, poll_interval=0)
        self.probe = mock.patch.object(release, "probe", side_effect=self.fake_probe)
        self.probe.start()
        self.addCleanup(self.probe.stop)
        self.auth = mock.patch.object(release, "authenticate", return_value="token")
        self.auth.start()
        self.addCleanup(self.auth.stop)
        self.channel = mock.patch.object(release, "channel_check")
        self.channel.start()
        self.addCleanup(self.channel.stop)
        self.visibility = "private"
        self.processing = "succeeded"
        self.sessions = 0
        self.thumbnail_calls = 0
        self.fail_thumbnail = False
        self.interrupt = False
        self.offset = 0
        self.complete = False
        self.insert_body = None
        self.update_body = None
        self.status_fields = {"license": "creativeCommon", "embeddable": False,
                              "publicStatsViewable": False, "containsSyntheticMedia": True}
        self.session_requests = []
        self.json_patch = mock.patch.object(release, "json_request", side_effect=self.fake_json)
        self.json_patch.start()
        self.addCleanup(self.json_patch.stop)
        self.request_patch = mock.patch.object(release, "request", side_effect=self.fake_request)
        self.request_patch.start()
        self.addCleanup(self.request_patch.stop)

    def fake_probe(self, path):
        if path == str(self.video):
            return {"format": {"duration": "60", "format_name": "mov,mp4"},
                    "streams": [{"codec_type": "video"}]}
        return {"streams": [{"codec_type": "video", "codec_name": "png"}]}

    def fake_json(self, url, token=None, method="GET", body=None, headers=None, allowed=()):
        if "/upload/youtube/v3/videos?" in url:
            self.sessions += 1
            self.insert_body = body
            return 200, {"Location": "https://www.googleapis.com/upload/youtube/session?secret=hidden"}, {}
        if method == "PUT":
            self.update_body = body
            self.visibility = body["status"]["privacyStatus"]
            return 200, {}, {}
        return 200, {}, {"items": [{
            "id": "video-id", "snippet": {"channelId": "approved"},
            "status": {"privacyStatus": self.visibility, "uploadStatus": "processed",
                       **self.status_fields},
            "processingDetails": {"processingStatus": self.processing},
        }]}

    def fake_request(self, url, method="GET", headers=None, data=None, allowed=()):
        if "/thumbnails/set?" in url:
            self.thumbnail_calls += 1
            if self.fail_thumbnail:
                raise release.ReleaseError("Thumbnail failed.")
            return 200, {}, b"{}"
        if not headers or headers.get("Authorization") != "Bearer " + "token":
            raise release.ReleaseError("Missing or invalid upload authorization.")
        self.session_requests.append((method, dict(headers), data))
        if data == b"":
            if self.complete:
                return 200, {}, b'{"id":"video-id"}'
            return 308, ({"Range": "bytes=0-%d" % (self.offset - 1)} if self.offset else {}), b""
        if self.interrupt:
            self.offset = 4
            self.interrupt = False
            raise release.ReleaseError("Interrupted.")
        self.assertEqual(headers["Content-Range"], "bytes %d-9/10" % self.offset)
        self.complete = True
        return 200, {}, b'{"id":"video-id"}'

    def test_missing_credentials(self):
        self.auth.stop()
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(release.ReleaseError, "Missing OAuth"):
                release.authenticate()

    def test_missing_management_permissions(self):
        self.auth.stop()
        with mock.patch.dict(os.environ, {
                "YOUTUBE_CLIENT_ID": "id", "YOUTUBE_CLIENT_SECRET": "secret",
                "YOUTUBE_REFRESH_TOKEN": "refresh"}, clear=True):
            with mock.patch.object(release, "request", side_effect=[
                    (200, {}, b'{"access_token":"token"}'),
                    (200, {}, b'{"scope":"https://www.googleapis.com/auth/youtube.upload"}')]):
                with self.assertRaisesRegex(release.ReleaseError, "permissions"):
                    release.run(self.args)
        self.assertEqual(self.sessions, 0)

    def test_wrong_channel_stops_before_upload(self):
        self.channel.stop()
        with mock.patch.object(release, "json_request", return_value=(200, {}, {"items": [{"id": "wrong"}]})):
            with self.assertRaisesRegex(release.ReleaseError, "does not match"):
                release.run(self.args)
        self.assertEqual(self.sessions, 0)

    def test_interrupted_upload_resumes_and_rerun_does_not_duplicate(self):
        self.interrupt = True
        with self.assertRaisesRegex(release.ReleaseError, "Interrupted"):
            release.run(self.args)
        release.run(self.args)
        release.run(self.args)
        self.assertEqual(self.sessions, 1)
        self.assertEqual(self.thumbnail_calls, 1)
        self.assertEqual([r[2] == b"" for r in self.session_requests], [True, False, True, False])
        self.assertEqual(self.session_requests[0][1]["Content-Range"], "bytes */10")
        self.assertEqual(self.session_requests[-1][1]["Content-Range"], "bytes 4-9/10")

    def test_fake_transport_rejects_unauthorized_session_requests(self):
        for data in (b"", b"chunk"):
            with self.assertRaisesRegex(release.ReleaseError, "authorization"):
                self.fake_request("https://www.googleapis.com/upload/youtube/session", "PUT", {}, data)

    def test_audience_is_required_by_cli(self):
        args = ["youtube_release.py", "--video", "v", "--thumbnail", "t",
                "--video-sha256", "0" * 64, "--thumbnail-sha256", "0" * 64,
                "--channel", "c", "--release-id", "r", "--state-dir", "/tmp", "--title", "t"]
        with mock.patch.object(release.sys, "argv", args), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                release.main()
        self.assertEqual(error.exception.code, 2)

    def test_audience_declaration_and_metadata_survive_release(self):
        for value in ("yes", "no"):
            with self.subTest(value=value):
                self.args.release_id = "audience-" + value
                self.args.made_for_kids = value
                self.args.action = "stage"
                self.visibility = "private"
                self.complete = False
                self.offset = 0
                self.status_fields["selfDeclaredMadeForKids"] = value != "yes"
                release.run(self.args)
                self.assertEqual(self.insert_body["status"],
                                 {"privacyStatus": "private", "selfDeclaredMadeForKids": value == "yes"})
                self.args.action = "release"
                release.run(self.args)
                self.assertEqual(self.update_body["status"], {
                    **self.status_fields, "privacyStatus": "unlisted",
                    "selfDeclaredMadeForKids": value == "yes"})

    def test_changed_audience_cannot_resume_release(self):
        self.interrupt = True
        with self.assertRaisesRegex(release.ReleaseError, "Interrupted"):
            release.run(self.args)
        self.args.made_for_kids = "yes"
        with self.assertRaisesRegex(release.ReleaseError, "different inputs"):
            release.run(self.args)
        self.assertEqual(self.sessions, 1)
        self.assertEqual(len(self.session_requests), 2)

    def test_untrusted_session_url_and_redirects_are_rejected(self):
        for url in ("http://www.googleapis.com/upload/youtube/session",
                    "https://www.googleapis.com.evil.example/upload/youtube/session",
                    "https://attacker@www.googleapis.com/upload/youtube/session",
                    "https://www.googleapis.com/other"):
            with self.subTest(url=url), self.assertRaises(release.ReleaseError):
                release.session_url(url)
        self.assertIsNone(release.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.com"))

    def test_thumbnail_failure_stops_release_and_can_retry(self):
        self.fail_thumbnail = True
        with self.assertRaisesRegex(release.ReleaseError, "Thumbnail"):
            release.run(self.args)
        self.assertEqual(self.visibility, "private")
        self.args.action = "release"
        with self.assertRaisesRegex(release.ReleaseError, "staging run"):
            release.run(self.args)
        self.fail_thumbnail = False
        self.args.action = "stage"
        release.run(self.args)
        self.args.action = "release"
        release.run(self.args)
        self.assertEqual(self.visibility, "unlisted")
        self.assertEqual(self.sessions, 1)

    def test_processing_failure_stays_private(self):
        self.processing = "failed"
        with self.assertRaisesRegex(release.ReleaseError, "processing failed"):
            release.run(self.args)
        self.assertEqual(self.visibility, "private")
        self.args.action = "release"
        with self.assertRaisesRegex(release.ReleaseError, "staging run"):
            release.run(self.args)

    def test_dry_run_never_uploads(self):
        self.args.action = "dry-run"
        release.run(self.args)
        self.assertEqual(self.sessions, 0)
        self.assertFalse((Path(self.tmp.name) / "release-1.json").exists())

    def test_changed_input_cannot_reuse_release_id(self):
        release.run(self.args)
        self.args.title = "different"
        with self.assertRaisesRegex(release.ReleaseError, "different inputs"):
            release.run(self.args)
        self.assertEqual(self.sessions, 1)

    def test_release_visibility_cannot_change_on_retry(self):
        release.run(self.args)
        self.args.action = "release"
        release.run(self.args)
        self.args.visibility = "public"
        with self.assertRaisesRegex(release.ReleaseError, "another visibility"):
            release.run(self.args)
        self.assertEqual(self.visibility, "unlisted")

    def test_state_directory_must_be_absolute_and_outside_checkout(self):
        for directory in ("", ".", self.tmp.name):
            self.args.state_dir = directory
            with mock.patch.dict(os.environ, {"GITHUB_WORKSPACE": self.tmp.name}):
                with self.assertRaisesRegex(release.ReleaseError, "State directory"):
                    release.run(self.args)
        self.assertEqual(self.sessions, 0)

    def test_rejects_bad_hash_and_long_video(self):
        self.args.video_sha256 = "0" * 64
        with self.assertRaisesRegex(release.ReleaseError, "SHA-256"):
            release.run(self.args)
        self.args.video_sha256 = hashlib.sha256(self.video.read_bytes()).hexdigest()
        with mock.patch.object(release, "probe", return_value={
                "format": {"duration": "43201", "format_name": "mp4"},
                "streams": [{"codec_type": "video"}]}):
            with self.assertRaisesRegex(release.ReleaseError, "12 hours"):
                release.run(self.args)
        self.assertEqual(self.sessions, 0)

    def test_expired_session_never_creates_a_replacement(self):
        self.interrupt = True
        with self.assertRaises(release.ReleaseError):
            release.run(self.args)
        with mock.patch.object(release, "request", side_effect=release.ReleaseError("session expired")):
            with self.assertRaisesRegex(release.ReleaseError, "session expired"):
                release.run(self.args)
        self.assertEqual(self.sessions, 1)


if __name__ == "__main__":
    unittest.main()
