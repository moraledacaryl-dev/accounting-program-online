"""Owner-reviewed readiness evidence only. Never grants access or edits env/roles."""
from datetime import datetime,timezone
import json,os,re
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field,field_validator
from typing import Literal
from sqlalchemy import select
from app.models.entities import User,UserRole,Role,RolePermission,Permission,UserPermissionOverride,ExternalEmployeeReference,FinancialAccount,AuditEvent
from app.services.auth_service import is_integration_username
from app.services.audit_service import record_audit
from app.services import account_setup as accounts

SOURCE='hidden_oasis_staff_payroll'
ACTION='staff_scope_review_draft'
PROFILES={
 'reception':{'label':'Reception','boxes':('reception_drawer','chiller','pool_money','vault'),'departments':{'reception','frontdesk'}},
 'bar':{'label':'Bartender','boxes':('bar_till',),'departments':{'bar','bartender'}},
 'cafe':{'label':'Café / Barista','boxes':('cafe_till',),'departments':{'cafe','barista','cafebarista','baristacafe','kitchenbarista','baristakitchen','kitchenandbarista','baristaandkitchen'}},
}
ONLINE=('owner_gcash','dad_gcash','bpi','metrobank','pnb')

class Review(BaseModel):
    model_config=ConfigDict(extra='forbid')
    local_user_id:int=Field(gt=0)
    canonical_staff_id:str=Field(min_length=1,max_length=120)
    profile:Literal['reception','bar','cafe']
    account_keys:list[str]=Field(max_length=6)
    manual_cash:bool=False
    custody:bool=False
    online_receipts:bool=False
    reason:str=Field(min_length=1,max_length=400)
    identity_verified:Literal[True]
    @field_validator('reason')
    @classmethod
    def note(cls,v):return accounts.clean_text(v,400)

def users(db):
    # Never load passwords/hashes, private contacts, payroll, or role credentials.
    rows=db.execute(select(User.id,User.username,User.full_name,User.role,User.is_active,User.must_change_password).where(User.role=='staff').order_by(User.username)).all()
    return [r for r in rows if r.is_active and not is_integration_username(r.username) and not r.username.casefold().startswith('audit_')]

def no_generic_roles(db,uid):
    if db.execute(select(UserRole.id).where(UserRole.user_id==uid).limit(1)).scalar_one_or_none() is not None:return False
    if db.execute(select(UserPermissionOverride.id).where(UserPermissionOverride.user_id==uid).limit(1)).scalar_one_or_none() is not None:return False
    # Mirror the existing bare-role fallback without calling its seeding helper.
    role=db.execute(select(Role.id).where(Role.code=='staff')).scalar_one_or_none()
    if role is not None:
        has_allowed=db.execute(select(RolePermission.id).join(Permission,Permission.id==RolePermission.permission_id)
            .where(RolePermission.role_id==role,RolePermission.allowed.is_(True),Permission.is_active.is_(True)).limit(1)).scalar_one_or_none()
        if has_allowed is not None:return False
    return True

def reference_groups(db):
    rows=db.execute(select(ExternalEmployeeReference.source_staff_id,ExternalEmployeeReference.employee_code,ExternalEmployeeReference.display_name,
        ExternalEmployeeReference.department,ExternalEmployeeReference.primary_department,ExternalEmployeeReference.active)
        .where(ExternalEmployeeReference.external_source==SOURCE).order_by(ExternalEmployeeReference.employee_code)).all()
    groups={}
    for row in rows:
        if row.source_staff_id:groups.setdefault(row.source_staff_id,[]).append(row)
    return groups

def canonical(db, groups=None):
    if groups is None:groups=reference_groups(db)
    return {key:rs[0] for key,rs in groups.items() if len(rs)==1 and rs[0].active}

def profile_match(ref,profile):
    depts=[accounts.normalized(v) for v in (ref.department,ref.primary_department) if v and v.strip()]
    allowed=PROFILES[profile]['departments']
    return bool(depts) and (all(d in allowed for d in depts) if profile=='reception' else any(d in allowed for d in depts))

def account_readiness(db, *, diagnostics=False):
    reviews,_=accounts.decisions(db)
    results={}
    for ident,(event,detail) in reviews.items():
        key=detail.get('identity_key')
        if key not in accounts.IDENTITIES:continue
        row=db.execute(select(FinancialAccount.id,FinancialAccount.name,FinancialAccount.code,FinancialAccount.account_type,FinancialAccount.currency,
            FinancialAccount.is_active,FinancialAccount.requires_daily_reconciliation,FinancialAccount.requires_physical_count)
            .where(FinancialAccount.id==ident)).one_or_none()
        if not row:continue
        compatible=(row.currency=='PHP' and row.account_type in accounts.IDENTITIES[key][1] and row.is_active
            and event.action==accounts.REUSE_ACTION and (detail.get('code'),detail.get('type'),detail.get('name'))==(row.code,row.account_type,row.name))
        ready=compatible and (key in ONLINE or (row.requires_daily_reconciliation and row.requires_physical_count))
        results[key]={'id':row.id,'code':row.code,'name':row.name,'type':row.account_type,'ready':bool(ready),
                      'status':'Verified active mapping' if ready else 'Opening, activation or count settings still required'}
        if diagnostics and compatible and not ready:
            results[key]['count_settings_missing'] = True
    return results

def drafts(db):
    rows=db.execute(select(AuditEvent).where(AuditEvent.entity_type=='staff_scope_review',AuditEvent.action==ACTION).order_by(AuditEvent.id)).scalars().all()
    items=[];local=set();canon=set()
    for row in rows:
        try:
            item=json.loads(row.after_json)
            if item['local_user_id'] in local or item['canonical_staff_id'] in canon:raise ValueError()
            local.add(item['local_user_id']);canon.add(item['canonical_staff_id'])
            items.append({**item,'reviewer':row.username,'id':row.id})
        except (ValueError,TypeError,KeyError,AttributeError):accounts.fail(503,'Scope review history requires owner inspection.')
    return items,local,canon

def flags():
    # Booleans only. Never expose config values or write them.
    return {'manual_cash':os.getenv('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED')=='true',
        'custody':os.getenv('ACCOUNTING_CASH_CUSTODY_ENABLED')=='true',
        'online_receipts':os.getenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED','').lower()=='true'}

def _identity_status(review, local, refs, bare):
    if not local:
        return 'Accounting login missing'
    if not local.is_active:
        return 'Accounting login disabled'
    if local.role != 'staff' or local.username != review.get('username') or not bare:
        return 'Accounting login or permissions changed'
    if not refs:
        return 'Staff ID missing from import'
    if len(refs) != 1:
        return 'Duplicate Staff ID in import'
    ref = refs[0]
    if not ref.active:
        return 'Staff ID inactive in import'
    if (any(getattr(ref, k) != review.get(k) for k in ('employee_code','department','primary_department'))
            or review.get('profile') not in PROFILES or not profile_match(ref, review['profile'])
            or not accounts.normalized(local.full_name or '')
            or accounts.normalized(local.full_name) != accounts.normalized(ref.display_name or '')):
        return 'Staff details changed or do not match'
    if local.must_change_password:
        return 'Password change required'
    return None


def _current_checks(db, saved, groups, bare):
    """Compare only previously reviewed pairs. Never use a draft for authorization."""
    if not saved:
        return
    from app.services import reception_payment_observation as payments, reception_daily_scope as policy
    ids = [r['local_user_id'] for r in saved]
    rows = db.execute(select(User.id, User.username, User.full_name, User.role, User.is_active, User.must_change_password)
                      .where(User.id.in_(ids))).all()
    local = {r.id:r for r in rows}
    scope = None
    unavailable = 'Unknown'
    if any(item.get('online_receipts') for item in saved):
        try:
            scope = payments.require_payment_scope(db)
        except HTTPException as exc:
            unavailable = 'Workflow off' if exc.status_code == 404 else 'Configuration unverified'
    links = dict(scope.staff_links) if scope else {}
    for item in saved:
        uid, sid = item['local_user_id'], item['canonical_staff_id']
        problem = _identity_status(item, local.get(uid), groups.get(sid), bare.get(uid))
        item['identity_ready'] = problem is None
        item['current_identity'] = problem or 'Matches Accounting and imported Staff record'
        if not item.get('online_receipts'):
            continue
        if problem or item['profile'] != 'reception':
            result = 'Identity check required'
        elif scope is None:
            result = unavailable
        elif uid not in links:
            result = 'Named link missing'
        elif links[uid] != sid:
            result = 'Staff ID differs from review'
        else:
            drawer = item.get('reviewed_accounts', {}).get('reception_drawer', {})
            if (scope.drawer_id, scope.drawer_code) != (drawer.get('id'), drawer.get('code')):
                result = 'Drawer differs from review'
            else:
                try:
                    result = 'Named link matches' if policy.staff_actor(db, scope, uid) == sid else 'Unknown'
                except HTTPException:
                    result = 'Named link unverified'
        item['online_link'] = result


def readiness(db,user):
    accounts.owner(user)
    saved,linked,canonical_linked=drafts(db)
    groups=reference_groups(db)
    actual=canonical(db,groups)
    maps=account_readiness(db, diagnostics=True)
    active=users(db)
    bare={r.id:no_generic_roles(db,r.id) for r in active}
    _current_checks(db,saved,groups,bare)
    return {'profiles':[{'key':key,'label':value['label'],'account_keys':list(value['boxes']),'online_receipts_allowed':key=='reception'} for key,value in PROFILES.items()],
      'users':[{'id':r.id,'username':r.username,'full_name':r.full_name,'password_change_required':bool(r.must_change_password),
                'zero_generic_roles':bare[r.id],'reviewed':r.id in linked} for r in active],
      'canonical':[{'staff_id':sid,'employee_code':r.employee_code,'name':r.display_name,'department':r.department,'primary_department':r.primary_department,
                    'profiles':[p for p in PROFILES if profile_match(r,p)],'reviewed':sid in canonical_linked}
                    for sid,r in actual.items() if any(profile_match(r,p) for p in PROFILES)],
      'accounts':maps,'drafts':saved,'flags_enabled':flags(),'activation':'Not authorized by this review'}

def create_review(db,user,payload):
    accounts.owner(user)
    accounts.lock_registry(db)
    if payload.local_user_id==user.id:accounts.fail(403,'An owner cannot be enrolled as staff.')
    local=next((r for r in users(db) if r.id==payload.local_user_id),None)
    if not local or not no_generic_roles(db,local.id):accounts.fail(403,'Use an active named bare Staff login with no generic roles or overrides.')
    ref=canonical(db).get(payload.canonical_staff_id)
    if not ref or not profile_match(ref,payload.profile):accounts.fail(422,'Canonical staff identity and approved department do not match.')
    # The owner explicitly confirms the same person; names must also agree
    # rather than guessing a nickname, employee number, or similar username.
    if not local.full_name or not ref.display_name or accounts.normalized(local.full_name)!=accounts.normalized(ref.display_name):
        accounts.fail(422,'Local and canonical full names must match before review.')
    _,linked,canonical_linked=drafts(db)
    if local.id in linked or ref.source_staff_id in canonical_linked:accounts.fail(409,'This individual already has an immutable scope review.')
    keys=payload.account_keys
    if len(set(keys))!=len(keys) or not set(keys)<=set(PROFILES[payload.profile]['boxes']):
        accounts.fail(422,'Choose only cash boxes assigned to this department.')
    if not any((payload.manual_cash,payload.custody,payload.online_receipts)):
        accounts.fail(422,'Choose at least one requested workflow.')
    if (payload.manual_cash or payload.custody) and not keys:accounts.fail(422,'Select actual assigned cash boxes.')
    if payload.online_receipts and (payload.profile!='reception' or 'reception_drawer' not in keys):
        accounts.fail(422,'Online evidence is Reception-only and requires its drawer.')
    if payload.online_receipts and not re.fullmatch(r'[1-9][0-9]{0,9}',ref.source_staff_id):
        accounts.fail(422,'Reception scope requires the exact numeric canonical Staff ID.')
    if payload.online_receipts and int(ref.source_staff_id)>2147483647:
        accounts.fail(422,'Reception canonical Staff ID is invalid.')
    maps=account_readiness(db);required=set(keys)|(set(ONLINE) if payload.online_receipts else set())
    blockers=[]
    if local.must_change_password:blockers.append('Staff first-login password change required.')
    blockers.extend('Account identity not ready: '+accounts.IDENTITIES[k][0] for k in sorted(required) if not maps.get(k,{}).get('ready'))
    if payload.manual_cash:blockers.append('Exact owner-reviewed standalone manual taxonomy and duplicate-source rules required.')
    if payload.custody:blockers.append('Single custody authority and Operations shift-close gate required.')
    if payload.online_receipts:blockers.append('Verified receiving account ownership and independent credit proof required.')
    blockers.append('Separate protected activation and named scope certification required.')
    snapshot={'local_user_id':local.id,'username':local.username,'canonical_staff_id':ref.source_staff_id,'employee_code':ref.employee_code,
              'department':ref.department,'primary_department':ref.primary_department,'profile':payload.profile,'account_keys':keys,
              'manual_cash':payload.manual_cash,'custody':payload.custody,'online_receipts':payload.online_receipts,
              'reviewed_accounts':{k:maps[k] for k in sorted(required) if k in maps},'blockers':blockers,
              'reason':payload.reason,'reviewed_at':datetime.now(timezone.utc).isoformat(timespec='seconds'),
              'state':'Review only — no access granted'}
    event=record_audit(db,entity_type='staff_scope_review',entity_id=local.id,action=ACTION,user=user,after=snapshot)
    db.flush();result={**snapshot,'reviewer':event.username,'id':event.id};db.commit();return result
