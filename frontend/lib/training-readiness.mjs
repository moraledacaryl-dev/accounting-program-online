// Reference-only rollout guide for the existing isolated course.
// Do not use this file to unlock live grants or count a lesson as completed.
export const readinessReviewDate = '29 December 2026';

const shared = {
  title: 'Before your first real Accounting shift',
  note: 'This is a readiness guide, not a new practice task or permission. Your existing exercises use fictional local records.',
};
const staff = {
  ...shared,
  intro: 'At the last live review, manual cash, physical cash counts and online receipt evidence were not enabled for named staff. Use your supervisor’s approved current process until they confirm your access.',
  steps: [
    'Sign in with your own approved Accounting login. Change your temporary password if asked. Never borrow a colleague’s or the owner’s login.',
    'Check your assigned duties, business date and cash location. If your login cannot see the correct work area, stop and tell your supervisor.',
    'Use your existing approved process to keep the receipt, reference, amount and payment type. Do not enter a second receipt for a sale already recorded in POS or Accounting.',
    'Physical cash: count what is actually in your assigned box, not the ledger balance. Do not treat an unused or unopened box as a counted zero.',
    'In the newer Accounting source, once your supervisor confirms the release and your access: save the actual count as Counted, or Difference needs review when there is a discrepancy. Saving a count does not approve or close it. Leave that to a different authorized named user in Approvals.',
    'At handover, report missing proof, unclear payment, or a difference in the count to the authorized reviewer. Do not change figures just to make them match.',
  ],
  question: 'You cannot see the cash box you expected to open. Should you use another person’s login or enter the count in a different box?',
  answer: 'No. Keep the amount and supporting evidence safe, then ask your supervisor to verify the box and your access.',
};
const reception = {
  ...staff,
  steps: [
    ...staff.steps.slice(0, 3),
    'Staying guests have complimentary pool access. Outside day visitors pay admission. Reception payment records and Security entrance counts are separate; never edit a guard’s record or invent a quantity.',
    'Before the updated pool or breakfast process is enabled, follow the approved existing procedure. Do not try a second entry because a connected panel is missing.',
    ...staff.steps.slice(3),
  ],
};
const finance = {
  ...shared,
  intro: 'Use the existing Accounting workflow and exact supporting evidence. Do not infer that a staff cash, pool or breakfast workflow is activated from a practice result.',
  steps: [
    'Identify the original record: business date, reference, actual account, tender and amount.',
    'Separate received evidence, pending review and a posted financial record. A submitted receipt or transfer request does not itself prove posting.',
    'Compare actual counts and authorized records independently. Hold a difference or uncertain account for review; do not force a match.',
    'For the newer Accounting source, once that release and access are confirmed: only a different authorized named user may review or close a saved count in Approvals. If a count is replaced, its previous review no longer applies.',
    'Check existing receipt, folio, bank or POS links before recording any separate authorized correction. Do not count transfers as sales.',
  ],
  question: 'A pending connected-team proposal looks like a payment. Do you record another receipt immediately?',
  answer: 'No. Locate the original, review its evidence and posting state, and follow the authorized review process.',
};
const owner = {
  ...shared,
  title: 'Owner: verify readiness before staff start real work',
  intro: 'The deployed source provides the owner setup and historical evidence screens. At the last live review, named staff cash and online receipt lanes were held, and the required custody openings had not all been established.',
  steps: [
    'Named staff readiness: match the named Accounting login to the same canonical Staff identity and verified department duties. Save scope review records intent only; it does not grant access or enable a feature.',
    'Account identity setup: compare every active and inactive bookkeeping identity. Reuse verified accounts; a separate identity draft stays inactive until its opening is established. Keep ambiguous historical identities held.',
    'Historical cash review: preview the reviewed source rows; Stage evidence only. Keep an unmatched or duplicate/noncash item held or excluded as appropriate. Evidence checked is still not posted.',
    'Cash counts: the amount can be entered as a total or counted by bill and coin pieces where authorized. A blank is not a counted zero. Keep opening, closing, and independent review separate.',
    'Before distributing instruction for the newer Accounting source, verify that a saved count remains distinct from review and close in Approvals. A different authorized named user is required, and replacing the count invalidates its previous review.',
    'Only start staff use after the exact named staff scope, cash box openings/custody, receiving account and applicable feature are verified. Check the actual staff sign-in and do not give broad roles as a shortcut.',
    'Pool day-visitor payments and independent entrance counts, restaurant sales and breakfast workflows require separate live authorization and proof. Do not publish training completion as a financial certification.',
    'For the newer complete-day Pool receipt review, after the release and assigned access are verified: an Other (non-Pool) receipt remains excluded only while its original checked report is still valid. For example, if a previously verified Pool receipt has a linked correction the next day, hold the day’s proof for review instead of keeping the old total or showing zero. An unrelated receipt is not a linked correction. Do not invent a refund or change the ledger just to clear the hold.',
  ],
  question: 'A staff scope is reviewed and a historical receipt is marked evidence checked. May staff begin posting new payments because those two reviews passed?',
  answer: 'No. Neither review grants staff access or posts a financial record. Verify the actual account, permission, feature and live workflow separately.',
};
const guides = Object.freeze({
  front_desk: reception,
  cashier: staff,
  accounting_admin: finance,
  manager: finance,
  auditor: finance,
  owner,
});

export function trainingReadinessFor(role) {
  return Object.hasOwn(guides, role) ? guides[role] : null;
}
