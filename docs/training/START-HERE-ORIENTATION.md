# Optional Front Desk orientation (private owner media)

This separate Start Here navigation tutorial is not a lesson, a final check or proof of attendance. Existing 41 lesson definitions, approved graded media, lesson IDs, course version and progress are unchanged. No production endpoints, financial records or credentials.

## Release and installation
1. Keep the current verified Windows and Mac Intel ZIPs unchanged. This source-only change needs a new native build for each desired platform. Verify the exact source commit, platform/architecture, package SHA256 and existing launcher, browser, recovery and course checks from Accounting Training Desktop. Never patch a signed app bundle or an already certified ZIP.
2. Start the new native package once and quit it fully before installing media. The native trainer uses the data root `%LOCALAPPDATA%\HiddenOasis\accounting-training` (Windows) or `~/.local/share/HiddenOasis/accounting-training` (macOS); a test/custom source launcher may use another marked `accounting-training` root. Verify `training-only.json` says application `hidden-oasis-accounting-training`, schema 1. Do not read or transfer learner data or session/trainer keys.
3. Keep final MP4 and its digest in the owner's private delivery folder, never a public repo or hosted workflow artifact. After the owner approves the exact reviewed final clip, calculate SHA256 again on the device; compare with the approved digest. Copy the MP4 into the existing or newly created data-root `approved-media` directory as `start-here-front-desk.mp4`. Reject symlinks; do not change installer files.
4. Merge one entry into `approved-media/manifest.json`, preserving every existing entry (especially approved graded lesson media). Stop if the existing manifest cannot be parsed as an object. Back up only the existing manifest privately and atomically replace it on the same filesystem. Do not set approved true until owner approves exact video bytes:

```json
{"start-here-front-desk":{"file":"start-here-front-desk.mp4","sha256":"<64 lowercase hex digits from approved clip>","approved":true}}
```

5. Reopen Training. Enrol/return to a fictional Front Desk path. Start Here should appear and play with sound. Check progress before/after playback is identical, the next graded lesson still opens, and the card and media URL are unavailable to signed-out and other-role sessions. Test the exact Windows and Intel packages separately. No card appears for unapproved, missing or changed bytes.
6. To remove the video, quit the app, remove only this manifest entry and optionally its unique MP4. Existing media and learner records remain untouched. The release ZIP hashes remain the same when sidecar media is installed exclusively outside the package.

The tutorial shows an isolated fictional trainer, including legacy practice account labels. These are not current operational account names; use the owner-reviewed production boxes and current supervisor instructions.
