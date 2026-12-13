# -TransformativeSLEEP
@TransformativeSLEEP-account

## Verified YouTube release

The manually dispatched **Verified YouTube release** workflow uses a dedicated
self-hosted runner and the YouTube Data API. It defaults to `dry-run`: this
checks the hashes and formats of the local inputs, OAuth permissions and the
authorized channel without uploading. No media URL is needed. Use only assets
whose rights and content have already been approved; do not use production
assets to test this workflow.

### Owner setup

1. Enable the YouTube Data API v3 in an owner-controlled Google Cloud project.
   Configure OAuth consent and an OAuth client, and authorize the **channel
   owner** for `https://www.googleapis.com/auth/youtube.force-ssl` using
   offline access to obtain a refresh token. Select the intended channel when
   authorizing. Follow Google's consent, verification and API audit requirements;
   API restrictions or an unverified project can prevent uploads or public
   visibility. Long videos additionally require a channel with long uploads
   enabled. Custom thumbnails must be enabled for the channel.
2. Create the GitHub environment `youtube-release`. Restrict it to trusted,
   protected branches and configure required reviewers. In that environment
   set secrets `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, and
   `YOUTUBE_REFRESH_TOKEN`. Never paste credentials into inputs, logs, or
   repository files. Protect who can dispatch workflows and approve deployments.
3. Provision a trusted, isolated, persistent Linux self-hosted runner labeled
   `youtube-release`, with Python 3.9+ and `ffprobe` installed. Never run untrusted
   PR code or share this runner with untrusted users. Store media on its private
   filesystem, outside the checkout, and prevent modification during a run.
   Create a durable runner-owned directory with mode `0700` outside the checkout
   and set the environment variable `YOUTUBE_RELEASE_STATE_DIR` to its absolute
   path. Back it up securely: it contains sensitive resumable session URLs and
   release metadata. Do not expose it as an artifact, cache, or log.
4. Record the approved destination **channel ID**, MP4 SHA-256, PNG/JPEG
   thumbnail SHA-256, title and description independently. Inputs must be
   readable local files on that runner. The video must have a video stream and be
   at most 12 hours; the thumbnail must be a PNG or JPEG up to 2 MiB.

The workflow runs code from the selected ref with access to the runner and
secrets. Branch restrictions and review are essential; an environment approval
is not a substitute for trusting the checked-out code and runner.

### Operating and recovery

1. Dispatch with `dry-run`, a unique `release_id` (letters, digits, `_`, `-`),
   absolute local paths, approved hashes, channel ID and metadata. Check the
   result. Hashes and metadata must remain unchanged for the same ID.
2. Dispatch `stage` with those same inputs. The tool creates a **private**
   video, applies the thumbnail and waits for successful processing. It reports
   the video ID and verified private status only after checking the API. A
   timeout, missing permission, thumbnail failure or processing failure is not
   a successful stage. Review the private video in YouTube Studio.
3. Only after approval, dispatch `release` with the same inputs and ID and
   explicitly select `unlisted` or `public`. A completed private staging run is
   required. The first release attempt binds that visibility to the ID, even
   if the attempt is interrupted. The tool rechecks processing and channel,
   changes visibility, then reads back and reports the verified video ID and
   status. A green run alone should not replace this verification.

Retry interruptions, pending processing or recoverable errors with **the same
release ID and inputs**, runner and state directory. The uploader queries the
saved resumable session and continues at YouTube's acknowledged offset; after
the video ID is saved, it never creates another video for that ID. Do not delete
or edit state to force a retry. If a session has expired or its result is
ambiguous, stop and investigate in YouTube Studio and the private state with
the channel owner; reconcile any existing video before deciding on a new ID.
Likewise, do not release after a failed thumbnail or processing operation.
YouTube can reject an upload for account restrictions or quota even after
preflight; those conditions cannot all be established without attempting it.
Never share session URLs, refresh tokens or private media locations in support
requests.

Run the local mocked tests with `python3 -m unittest discover -s tests -v`.
