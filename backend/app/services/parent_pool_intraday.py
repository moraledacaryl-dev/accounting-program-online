"""Aggregate existing reports only. Never post, match by amount or certify a day."""
from decimal import Decimal
from hashlib import sha256

from sqlalchemy import or_, select

from app.services import pool_complete_day as register, pool_online_tariff
from app.services.pool_complete_day import (CashEntry, Observation, Totals, Tx, User,
                                            cash, online, payment, policy, require)


def _cash_reports(db, day, ctx):
    cfg, account, _, window, mapping, binding = ctx
    for tx, meta in cash.scoped_rows(db, day, account, mapping):
        recorder = db.get(User, meta['actor'])
        require(recorder and recorder.username == tx.created_by
                and cash.lane.actor(db, cfg, recorder)['staff_id'] == meta['staff'])
        require(tx.external_id == sha256(tx.reference_no.encode()).hexdigest()
                and window[1] <= cash.instant(tx.transaction_at) < window[2]
                and cash.instant(tx.transaction_at) <= register.now())
        proof = db.execute(select(CashEntry).where(CashEntry.transaction_id == tx.id)).scalar_one_or_none()
        if tx.status == 'approved':
            if proof:
                cash.read_entry(db, proof, tx, meta, window, binding)
            else:
                cash.approval(db, tx, meta, window)
        else:
            require(not proof and not tx.posted_at and not tx.approved_by)
            if tx.status == 'cancelled':
                review = cash.lane.prior_review(tx)
                require(review and review['reviewer_id'] != recorder.id
                        and tx.notes.splitlines()[1].startswith('Cancelled: Daily cash review '))
                reviewer = db.get(User, review['reviewer_id'])
                require(reviewer and reviewer.username == review['reviewer'])
                cash.lane.reviewer(cfg, reviewer)
                continue
            require(tx.status == 'pending_approval' and len(tx.notes.splitlines()) == 1)
            cash.check_original_rate(db, tx, meta)
        register.check_cash_reference(db, tx)
        yield ('cash', tx.reference_no, tx.amount, meta['pool_adults'], meta['pool_children'], proof is not None)


def _online_reports(db, day, access, scope):
    window = online.window(day)
    destinations = {d['key']: d for d in scope['friendly_destinations']}
    rows = db.execute(select(Observation).where(
        or_(Observation.business_date == day, Observation.pool_service_date == day),
        Observation.payment_purpose == 'pool').limit(1001)).scalars().all()
    require(len(rows) <= 1000)
    for row in rows:
        require(row.business_date == day and all(getattr(row, k) == v for k, v in window.items()))
        require(policy.staff_actor(db, access, row.actor_id) == row.canonical_staff_id)
        destination = destinations[row.reported_destination_key]
        require(row.method in ('gcash', 'bank_transfer') and destination['method'] == row.method
                and destination['id'] == row.reported_destination_account_id
                and destination['code'] == row.reported_destination_account_code)
        require(row.normalized_receipt_no == payment._normalized_ref(row.issuer_receipt_no)
                and row.normalized_online_reference == payment._normalized_ref(row.online_reference))
        status = online.verification(db, row)
        require(status in ('reported_only', 'received_pending_canonical', 'verified_linked'))
        if status == 'reported_only':
            require(row.status == 'unconfirmed' and not row.has_candidate_duplicate
                    and row.revision == 1 and row.existing_transaction_id is None)
            # Unconfirmed rows have no owner proof yet. Recheck the original
            # submission fingerprint and any attached rate before reporting.
            evidence = pool_online_tariff.read(db, row)
            require(not pool_online_tariff.hold(evidence))
        if status != 'verified_linked':
            refs = (row.online_reference, row.issuer_receipt_no, row.verified_credit_reference)
            require(not payment._other_observation_candidates(db, refs, row.id))
            candidate = None
            if status == 'received_pending_canonical':
                # A new exact posted credit may arrive before the owner links it.
                # Recheck its evidence, but keep this report pending until that action.
                candidate = db.execute(select(Tx).where(
                    payment._normalized_column(Tx.reference_no) == row.normalized_credit_reference
                ).limit(2)).scalar_one_or_none()
                if candidate:
                    online.canonical_tx(db, row, candidate, online.credit_snapshot(row, online._credit_values(row)))
            require(not payment._reference_candidates(db, refs, exclude_tx_id=candidate.id if candidate else None))
        # A linked transaction is proof of this report, never another collection.
        yield (row.method, row.issuer_receipt_no, row.amount, row.pool_adults,
               row.pool_children, status == 'verified_linked')


def _totals(rows):
    if not rows:
        return None
    return Totals(receipt_count=len(rows), centavos=sum(r[0] for r in rows),
                  adults=sum(r[1] for r in rows), children=sum(r[2] for r in rows)).model_dump()


def reports(db, day, pin, *, include_bank=False):
    access = payment.require_payment_scope(db)
    require(online.enabled())
    ctx = cash.source_binding(db, cash.lane.config(), day)
    _, _, taxonomy, scope = register.source_binding(db, day, register.checked_policy(), ctx)
    require(register.configuration_revision(scope) == pin and register.now() >= ctx[3][1])
    # A refund, reversal or adjustment invalidates a gross-only projection.
    cash.require_transfer_free_day(db, day, ctx[1])
    affected = select(Tx.id).where(
        Tx.transaction_date == day.isoformat(), Tx.module == taxonomy['module'],
        Tx.category == taxonomy['category'], Tx.subcategory == taxonomy['bucket'],
        Tx.level3_item == taxonomy['item'],
        or_(Tx.is_reversed.is_not(False), Tx.reversed_from_id.is_not(None),
            Tx.direction != 'in', Tx.status.not_in(('posted', 'approved'))))
    require(db.execute(affected.limit(1)).first() is None)

    buckets = {'cash': [], 'gcash': []}
    if include_bank:
        buckets['bank_transfer'] = []
    seen = set()
    for source in (_cash_reports(db, day, ctx), _online_reports(db, day, access, scope)):
        for method, receipt, amount, adults, children, verified in source:
            ref = payment._normalized_ref(receipt)
            require(ref and ref not in seen and len(seen) < 1000)
            seen.add(ref)
            cents = Decimal(str(amount)) * 100
            require(cents > 0 and cents == cents.to_integral_value())
            require(all(type(n) is int and 0 <= n <= 1000 for n in (adults, children))
                    and adults + children > 0)
            if method in buckets:
                buckets[method].append((int(cents), adults, children, verified))
    require(any(buckets.values()))
    return {('bank' if method == 'bank_transfer' else method):
            {'submitted': _totals(rows), 'verified': _totals([r for r in rows if r[3]])}
            for method, rows in buckets.items()}
