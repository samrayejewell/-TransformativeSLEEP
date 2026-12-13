#!/usr/bin/env python3
"""Private, resumable YouTube releases. See README for the operator protocol."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


API = "https://www.googleapis.com/youtube/v3/"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/"
SCOPES = {
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
}
CHUNK = 8 * 1024 * 1024


class ReleaseError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def request(url, method="GET", headers=None, data=None, allowed=()):
    try:
        with OPENER.open(urllib.request.Request(url, data=data, headers=headers or {}, method=method), timeout=120) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        if error.code in allowed:
            return error.code, error.headers, b""
        raise ReleaseError("YouTube request failed (HTTP %s); check permissions and quota." % error.code) from None
    except (OSError, ValueError):
        raise ReleaseError("Network request failed; retry with the same release ID.") from None


def json_request(url, token=None, method="GET", body=None, headers=None, allowed=()):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    status, response_headers, data = request(url, method, headers, body, allowed)
    try:
        return status, response_headers, json.loads(data) if data else {}
    except (ValueError, UnicodeDecodeError):
        raise ReleaseError("Invalid response from YouTube.") from None


def endpoint(base, resource, **params):
    return base + resource + "?" + urllib.parse.urlencode(params)


def authenticate():
    names = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
    values = [os.environ.get(name) for name in names]
    if not all(values):
        raise ReleaseError("Missing OAuth credentials.")
    data = urllib.parse.urlencode(dict(zip(
        ("client_id", "client_secret", "refresh_token"), values
    )) | {"grant_type": "refresh_token"}).encode()
    _, _, raw = request("https://oauth2.googleapis.com/token", "POST",
                        {"Content-Type": "application/x-www-form-urlencoded"}, data)
    try:
        token = json.loads(raw)["access_token"]
    except (ValueError, KeyError, TypeError):
        raise ReleaseError("OAuth token response was invalid.") from None
    data = urllib.parse.urlencode({"access_token": token}).encode()
    _, _, raw = request("https://oauth2.googleapis.com/tokeninfo", "POST",
                        {"Content-Type": "application/x-www-form-urlencoded"}, data)
    try:
        scopes = set(json.loads(raw)["scope"].split())
    except (ValueError, KeyError, TypeError):
        raise ReleaseError("Cannot verify OAuth permissions.") from None
    if not SCOPES.intersection(scopes):
        raise ReleaseError("OAuth grant lacks required YouTube management permissions.")
    return token


def channel_check(token, expected, duration):
    _, _, result = json_request(endpoint(API, "channels", part="id,status", mine="true"), token)
    channels = result.get("items", [])
    if len(channels) != 1 or channels[0].get("id") != expected:
        raise ReleaseError("Authorized channel does not match the approved destination.")
    if duration > 15 * 60 and channels[0].get("status", {}).get("longUploadsStatus") != "allowed":
        raise ReleaseError("Channel is not verified for uploads longer than 15 minutes.")


def sha256(file):
    digest = hashlib.sha256()
    file.seek(0)
    for block in iter(lambda: file.read(1024 * 1024), b""):
        digest.update(block)
    file.seek(0)
    return digest.hexdigest()


def probe(path):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration,format_name:stream=codec_type,codec_name",
             "-of", "json", str(path)], capture_output=True, check=True, timeout=60)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ReleaseError("ffprobe could not validate an input file.") from None


def validate_assets(video, thumbnail, expected_video, expected_thumbnail):
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_video) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected_thumbnail):
        raise ReleaseError("Expected SHA-256 values must be 64 hexadecimal characters.")
    if sha256(video) != expected_video.lower() or sha256(thumbnail) != expected_thumbnail.lower():
        raise ReleaseError("Input SHA-256 does not match the approved hash.")
    info = probe(video.name)
    try:
        duration = float(info["format"]["duration"])
        formats = info["format"]["format_name"].split(",")
        streams = info["streams"]
    except (KeyError, TypeError, ValueError):
        raise ReleaseError("Video metadata is incomplete.") from None
    if not 0 < duration <= 43200 or "mp4" not in formats or not any(s.get("codec_type") == "video" for s in streams):
        raise ReleaseError("Video must be a valid MP4 with video and duration at most 12 hours.")
    thumbnail.seek(0)
    magic = thumbnail.read(8)
    thumbnail.seek(0)
    mime = ("image/png" if magic == b"\x89PNG\r\n\x1a\n" else
            "image/jpeg" if magic.startswith(b"\xff\xd8\xff") else None)
    image = probe(thumbnail.name)
    codecs = [s.get("codec_name") for s in image.get("streams", []) if s.get("codec_type") == "video"]
    if not mime or (mime == "image/png" and "png" not in codecs) or (mime == "image/jpeg" and "mjpeg" not in codecs) or os.fstat(thumbnail.fileno()).st_size > 2 * 1024 * 1024:
        raise ReleaseError("Thumbnail must be a valid PNG or JPEG no larger than 2 MiB.")
    return duration, mime


def save_state(path, state):
    fd, name = tempfile.mkstemp(prefix=".release-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(state, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextlib.contextmanager
def locked_state(directory, release_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", release_id):
        raise ReleaseError("Release ID must contain only letters, numbers, underscores or hyphens.")
    if not directory or not Path(directory).is_absolute():
        raise ReleaseError("State directory must be an absolute persistent path outside the checkout.")
    directory = Path(directory).resolve()
    workspace = os.environ.get("GITHUB_WORKSPACE")
    if workspace and directory.is_relative_to(Path(workspace).resolve()):
        raise ReleaseError("State directory must be outside the checkout.")
    st = directory.stat()
    if not directory.is_dir() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ReleaseError("State directory must be owned by the runner and inaccessible to other users.")
    lock = directory / (release_id + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield directory / (release_id + ".json")


def session_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "www.googleapis.com" or parts.port not in (None, 443) or parts.username or parts.password or not parts.path.startswith("/upload/youtube/"):
        raise ReleaseError("Invalid resumable session; stop and recover manually.")
    return url


def upload(video, token, state, path, title, description, made_for_kids):
    size = os.fstat(video.fileno()).st_size
    if "session" not in state:
        _, headers, _ = json_request(
            endpoint(UPLOAD, "videos", uploadType="resumable", part="snippet,status"), token,
            "POST", {"snippet": {"title": title, "description": description},
                     "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": made_for_kids}},
            {"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"})
        state["session"] = session_url(headers.get("Location", ""))
        save_state(path, state)
    url = session_url(state["session"])
    status, headers, data = request(url, "PUT", {"Authorization": "Bearer " + token,
                                                 "Content-Length": "0", "Content-Range": "bytes */%d" % size}, b"", (308,))
    while status == 308:
        range_header = headers.get("Range")
        if range_header and not re.fullmatch(r"bytes=0-\d+", range_header):
            raise ReleaseError("Invalid resumable upload offset.")
        offset = int(range_header.split("-")[1]) + 1 if range_header else 0
        if offset >= size:
            raise ReleaseError("Upload state is ambiguous; recover manually without starting another upload.")
        video.seek(offset)
        chunk = video.read(min(CHUNK, size - offset))
        if not chunk:
            raise ReleaseError("Input changed during upload.")
        status, headers, data = request(url, "PUT", {
            "Authorization": "Bearer " + token,
            "Content-Length": str(len(chunk)), "Content-Type": "video/mp4",
            "Content-Range": "bytes %d-%d/%d" % (offset, offset + len(chunk) - 1, size),
        }, chunk, (308,))
    try:
        state["video_id"] = json.loads(data)["id"]
    except (ValueError, KeyError, TypeError):
        raise ReleaseError("Upload result is ambiguous; retry the same release ID.") from None
    save_state(path, state)


def video_status(token, video_id, channel):
    _, _, result = json_request(endpoint(API, "videos", part="snippet,status,processingDetails", id=video_id), token)
    items = result.get("items", [])
    if len(items) != 1 or items[0].get("snippet", {}).get("channelId") != channel:
        raise ReleaseError("Uploaded video could not be verified on the approved channel.")
    return items[0]


def run(args):
    token = authenticate()
    with open(args.video, "rb") as video, open(args.thumbnail, "rb") as thumbnail:
        duration, mime = validate_assets(video, thumbnail, args.video_sha256, args.thumbnail_sha256)
        channel_check(token, args.channel, duration)
        binding = {"video_sha256": args.video_sha256.lower(), "thumbnail_sha256": args.thumbnail_sha256.lower(),
                   "channel": args.channel, "title": args.title, "description": args.description,
                   "made_for_kids": args.made_for_kids == "yes"}
        if args.action == "dry-run":
            print("Validated approved inputs and destination; no upload performed.")
            return
        with locked_state(args.state_dir, args.release_id) as path:
            if path.exists():
                with path.open() as file:
                    state = json.load(file)
                if state.get("binding") != binding:
                    raise ReleaseError("Release ID is already bound to different inputs or metadata.")
            else:
                state = {"binding": binding}
                save_state(path, state)
            if args.action == "release" and not state.get("staged"):
                raise ReleaseError("A successful private staging run is required before release.")
            if args.action == "release":
                if "release_visibility" in state and state["release_visibility"] != args.visibility:
                    raise ReleaseError("Release ID is already bound to another visibility.")
                if "release_visibility" not in state:
                    state["release_visibility"] = args.visibility
                    save_state(path, state)
            if "video_id" not in state:
                upload(video, token, state, path, args.title, args.description, binding["made_for_kids"])
            video_id = state["video_id"]
            info = video_status(token, video_id, args.channel)
            privacy = info.get("status", {}).get("privacyStatus")
            if privacy != "private" and not (args.action == "release" and privacy == args.visibility):
                raise ReleaseError("Video is not private; verify its visibility before proceeding.")
            if not state.get("thumbnail_applied"):
                if privacy != "private":
                    raise ReleaseError("Cannot apply an unverified thumbnail to a non-private video.")
                thumbnail.seek(0)
                request(endpoint(UPLOAD, "thumbnails/set", videoId=video_id, uploadType="media"),
                        "POST", {"Authorization": "Bearer " + token, "Content-Type": mime}, thumbnail.read())
                state["thumbnail_applied"] = True
                save_state(path, state)
            for attempt in range(args.poll_attempts):
                info = video_status(token, video_id, args.channel)
                processing = info.get("processingDetails", {}).get("processingStatus")
                upload_status = info.get("status", {}).get("uploadStatus")
                if processing == "failed" or processing == "terminated" or upload_status in ("failed", "rejected", "deleted"):
                    raise ReleaseError("YouTube processing failed; inspect the private video in Studio.")
                if processing == "succeeded" and upload_status == "processed":
                    break
                if attempt + 1 < args.poll_attempts:
                    time.sleep(args.poll_interval)
            else:
                raise ReleaseError("Processing is not complete; retry the same release ID.")
            if args.action == "release" and info["status"].get("privacyStatus") != args.visibility:
                if info["status"].get("privacyStatus") != "private":
                    raise ReleaseError("Video visibility changed unexpectedly; stop and inspect it.")
                status = {key: info["status"][key] for key in
                          ("license", "embeddable", "publicStatsViewable",
                           "selfDeclaredMadeForKids", "containsSyntheticMedia")
                          if key in info["status"]}
                status["privacyStatus"] = args.visibility
                status["selfDeclaredMadeForKids"] = binding["made_for_kids"]
                json_request(endpoint(API, "videos", part="status"), token, "PUT",
                             {"id": video_id, "status": status})
            verified = video_status(token, video_id, args.channel)
            expected = args.visibility if args.action == "release" else "private"
            if (verified.get("status", {}).get("privacyStatus") != expected or
                    verified.get("status", {}).get("uploadStatus") != "processed" or
                    verified.get("processingDetails", {}).get("processingStatus") != "succeeded"):
                raise ReleaseError("Final video status could not be verified.")
            if args.action == "stage":
                state["staged"] = True
                save_state(path, state)
            print("Video ID: %s; verified: %s, processing succeeded, thumbnail applied." % (video_id, expected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("video", "thumbnail", "video-sha256", "thumbnail-sha256", "channel", "release-id", "state-dir", "title"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--description", default="")
    parser.add_argument("--made-for-kids", choices=("yes", "no"), required=True,
                        help="Explicit audience declaration: is this video made for kids?")
    parser.add_argument("--action", choices=("dry-run", "stage", "release"), default="dry-run")
    parser.add_argument("--visibility", choices=("unlisted", "public"), default="unlisted")
    parser.add_argument("--poll-attempts", type=int, default=30)
    parser.add_argument("--poll-interval", type=int, default=60)
    args = parser.parse_args()
    if args.poll_attempts < 1 or args.poll_interval < 0:
        parser.error("poll attempts must be positive and interval nonnegative")
    try:
        run(args)
    except (ReleaseError, OSError, ValueError, KeyError, TypeError) as error:
        print("Release stopped: %s" % (error if isinstance(error, ReleaseError) else "local input or state error; inspect privately."), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
