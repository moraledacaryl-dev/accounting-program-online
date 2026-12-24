# Reception: confirm breakfast for this morning (owner review)

This is a training-only preview based on Accounting production `1cc26ae3e6dd1d75faea8b8bbd08d27f70b1a639`. No active employee course, final exam, existing lesson ID, history or video approval has changed. The preview is closed by default.

## Simple workflow
1. Open the correct booking. Check the service date, not arrival day.
2. Read the confirmed included meals for that date. Yesterday's remaining meals do not carry into today. Checkout morning is eligible.
3. Confirm the exact number included on the booking. Check the box and press **Confirm allowance** once.
4. Cashier takes each guest's choice and any extra meals in POS. Reception does not mark meals served, record payments or enter a second sale here.

The guided practice contains one fictional booking, yesterday's 3 included meals with one fictional reserved slot, and today's separate checkout allowance. The current owner-set extra price defaults to PHP 200. No external connection, real guest or payment is used. The POS link is disabled inside practice.

## Owner approval and supervisor unlock
- Review the privately supplied caption demonstration, `BF-RECEPTION-01 - Confirm breakfast allowance - OWNER REVIEW.mp4` (SHA256 `a6b72e051709b9a20e631a8af7119ea6f38c8d4509beb80abe209208b5495703`). No external link, file or approved manifest is bundled in this branch.
- Only after owner review, use the standalone training data directory's existing `approved-media` mechanism. Add the reviewed file as `BF-RECEPTION-01.mp4` and merge the single lesson entry into its existing local manifest. Do not replace previous approvals. `approved` must be true for a reviewed video; the sample below deliberately remains false.
- Reception chooses **Supervisor: breakfast preview** and the authorized supervisor enters the trainer's local key. Other roles are refused. The key is not stored in browser storage. The learner watches the approved video, answers both questions, then starts practice. Revision changes require fresh approval/unlock/quiz.
- No employee release, media publication, credential provisioning, payment, or real operational change has been performed.

```json
{"reception-breakfast-allowance-preview":{"approved":false,"file":"BF-RECEPTION-01.mp4","sha256":"a6b72e051709b9a20e631a8af7119ea6f38c8d4509beb80abe209208b5495703"}}
```

Saved evidence requires today's exact allowance and yesterday's original slot unchanged, with unchanged accounting, cash, bank and other business records. The isolated connection cannot call service-only endpoints or the network. Practice result is not a production skill authorization.
