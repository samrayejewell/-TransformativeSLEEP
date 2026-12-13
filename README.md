# -TransformativeSLEEP
@TransformativeSLEEP-account

## Verified YouTube release

The YouTube Data API CLI defaults to `dry-run`: it checks hashes and formats of
local inputs, OAuth permissions and the authorized channel without uploading.
No media URL is needed. Use only assets whose rights and content have already
been approved; use synthetic assets and mocked API calls for testing.

### Owner setup

1. Enable the YouTube Data API v3 in an owner-controlled Google Cloud project.
   Configure OAuth consent and an OAuth client, and authorize the **channel
   owner** for `https://www.googleapis.com/auth/youtube.force-ssl` using
   offline access to obtain a refresh token. Select the intended channel when
   authorizing. Follow Google's consent, verification and API audit requirements;
   API restrictions or an unverified project can prevent uploads or public
   visibility. Long videos additionally require a channel with long uploads
   enabled. Custom thumbnails must be enabled for the channel.
2. Run only reviewed, trusted code in an isolated private Linux environment with
   Python 3.9+ and `ffprobe`. Do not run untrusted code in that environment.
   Securely provide `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, and
   `YOUTUBE_REFRESH_TOKEN` as environment variables from private secret storage.
   Never paste credentials into commands, logs, or repository files; disable
   shell tracing and prevent untrusted users from accessing the environment.
3. Store media on the private filesystem, outside the checkout, and prevent
   modification during a run. Create a durable, operator-owned directory with
   mode `0700` outside the checkout for `--state-dir`. Back it up securely: it
   contains sensitive resumable session URLs and release metadata. Do not expose
   it as an artifact, cache, or log.
4. Record the approved destination **channel ID**, MP4 SHA-256, PNG/JPEG
   thumbnail SHA-256, title, description and explicit made-for-kids audience
   declaration independently. Inputs must be readable local files. The video
   must have a video stream and be at most 12 hours; the thumbnail must be a
   PNG or JPEG up to 2 MiB. The operator is responsible for selecting the
   correct audience; the CLI does not infer it.

### Operating and recovery

1. Run the CLI from the reviewed checkout using the local paths, approved
   hashes, channel ID, a unique release ID (letters, digits, `_`, `-`) and
   metadata. `--made-for-kids yes` or `--made-for-kids no` is required on
   every invocation. The default action is `dry-run`. For example, substitute
   approved values locally (do not put secrets in command arguments):

   ```sh
   python3 production/youtube_release.py \
     --video /private/video.mp4 --video-sha256 VIDEO_SHA256 \
     --thumbnail /private/thumbnail.png --thumbnail-sha256 THUMBNAIL_SHA256 \
     --channel CHANNEL_ID --release-id RELEASE_ID --state-dir /private/release-state \
     --title TITLE --description DESCRIPTION --made-for-kids no
   ```

   Check the result. Hashes and metadata, including the audience declaration,
   must remain unchanged for the same ID.
2. Run again with `--action stage` and the same inputs. The tool creates a **private**
   video, applies the thumbnail and waits for successful processing. It reports
   the video ID and verified private status only after checking the API. A
   timeout, missing permission, thumbnail failure or processing failure is not
   a successful stage. Review the private video in YouTube Studio.
3. Only after approval, run with `--action release`, the same inputs and ID and
   select `--visibility unlisted` or `--visibility public`. A completed private staging run is
   required. The first release attempt binds that visibility to the ID, even
   if the attempt is interrupted. The tool rechecks processing and channel,
   changes visibility, then reads back and reports the verified video ID and
   status. A green run alone should not replace this verification.

Retry interruptions, pending processing or recoverable errors with **the same
release ID and inputs**, environment and state directory. The uploader queries the
saved resumable session and continues at YouTube's acknowledged offset; after
the video ID is saved, it never creates another video for that ID. Do not delete
or edit state to force a retry. If a session has expired or its result is
ambiguous, stop and investigate in YouTube Studio and the private state with
the channel owner; reconcile any existing video before deciding on a new ID.
State created by an older CLI without an audience declaration cannot be reused
automatically; stop and reconcile it manually rather than replacing it.
Likewise, do not release after a failed thumbnail or processing operation.
YouTube can reject an upload for account restrictions or quota even after
preflight; those conditions cannot all be established without attempting it.
Never share session URLs, refresh tokens or private media locations in support
requests.

Run the local mocked tests with `python3 -m unittest discover -s tests -v`.
