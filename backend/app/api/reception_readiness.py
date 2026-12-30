"""Owner setup diagnostics only. No ledger reads, access grants or shift inference."""
from fastapi import HTTPException

from app.api import reception_transactions as browser
from app.services import cash_custody, daily_cash_lane as cash, reception_daily_scope as daily
from app.services import reception_payment_observation as payments, staff_scope_setup as setup


def _matches(mapping, candidate):
    return bool(mapping and mapping['ready'] and candidate and
                (mapping['id'], mapping['code']) == (candidate['id'], candidate['code']))


def _box(mapping):
    if mapping and mapping.get('count_settings_missing'):
        return 'Check daily reconciliation and physical counts'
    return 'Mapping ready' if mapping and mapping['ready'] else 'Review account identity'


def _destinations(db, maps):
    try:
        reported = payments._reported_destinations(db)
    except HTTPException:
        return 'Check receiving account configuration'
    if not reported:
        return 'Five labelled destinations missing'
    if not all(_matches(maps.get('bpi' if key == 'owner_bpi' else key), value)
               for key, value in reported.items()):
        return 'Check destinations against reviewed accounts'
    return 'Five destinations match'


def _counts(db, scope, person, item, maps):
    try:
        grant = cash.actor(db, scope, person)
    except HTTPException:
        return 'Check named count access'
    if (grant['staff_id'] != item['canonical_staff_id'] or
            set(grant['accounts']) != set(item['account_keys'])):
        return 'Count assignment differs from review'
    for key in grant['accounts']:
        actual = scope['accounts'][key]
        if (not _matches(maps.get(key), actual) or actual['type'] != maps[key]['type']
                or not _matches(maps[key], item['reviewed_accounts'].get(key))):
            return 'Check assigned boxes against review'
    return 'Count assignment matches'


def reception_checks(db, owner, data):
    setup.accounts.owner(owner)
    maps = data['accounts']
    drawer = maps.get('reception_drawer')
    checks = {setup.accounts.IDENTITIES[key][0]: _box(maps.get(key))
              for key in setup.PROFILES['reception']['boxes']}
    checks['Receiving accounts'] = _destinations(db, maps)
    checks['Workflow links'] = 'Configured on' if browser.workflow_links_enabled() else 'Off'
    checks['Browser'] = 'Off'
    users = browser.browser_users()
    if browser.browser_enabled():
        try:
            _, ident, code = browser.configured_scope('ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED')
            matches = _matches(drawer, {'id': ident, 'code': code})
            checks['Browser'] = 'Drawer matches' if matches else 'Check summary drawer'
        except HTTPException:
            checks['Browser'] = 'Check summary configuration'

    scope = custody = None
    try:
        scope = daily.require_scope(db)
    except HTTPException as exc:
        checks['Daily scope'] = 'Off' if exc.status_code == 404 else 'Check drawer and named scope'
    else:
        checks['Daily scope'] = ('Drawer matches' if _matches(drawer, {'id': scope.drawer_id,
                                   'code': scope.drawer_code}) else 'Check reviewed drawer')
        try:
            daily.reviewer_actor(db, scope, owner.id)
            checks['Your daily review access'] = 'Granted'
        except HTTPException:
            checks['Your daily review access'] = 'Independent reviewer access missing'

    try:
        custody = cash_custody.scope()
    except HTTPException as exc:
        checks['Count scope'] = 'Off' if exc.status_code == 404 else 'Check count configuration'
    else:
        checks['Count scope'] = 'Configured'
        try:
            cash.reviewer(custody, owner)
            checks['Your count review access'] = 'Granted'
        except HTTPException:
            checks['Your count review access'] = 'Independent reviewer access missing'

    reviews = [r for r in data['drafts'] if r['profile'] == 'reception']
    people = {r.id: r for r in setup.users(db)} if reviews else {}
    checks['Named Reception staff'] = 'See reviewed scopes' if reviews else 'Review a named employee'
    for item in reviews:
        uid = item['local_user_id']
        if not item['identity_ready'] or uid not in people:
            item['reception_checks'] = {'Access': 'Resolve identity first'}
            continue
        result = item['reception_checks'] = {}
        if browser.browser_enabled():
            result['Browser list'] = 'Listed' if uid in users else 'Named login missing'
        if scope:
            try:
                sid = daily.staff_actor(db, scope, uid)
                if sid != item['canonical_staff_id']:
                    result['Daily access'] = 'Staff ID differs from review'
                elif not _matches(drawer, item['reviewed_accounts'].get('reception_drawer')):
                    result['Daily access'] = 'Check drawer against staff review'
                else:
                    result['Daily access'] = 'Named identity matches'
            except HTTPException:
                result['Daily access'] = 'Check named daily access'
        if custody and item['custody']:
            result['Counts'] = _counts(db, custody, people[uid], item, maps)
        if item['online_receipts'] and not all(
                _matches(maps.get(k), item['reviewed_accounts'].get(k)) for k in setup.ONLINE):
            result['Online accounts'] = 'Check five accounts against staff review'
    return checks
