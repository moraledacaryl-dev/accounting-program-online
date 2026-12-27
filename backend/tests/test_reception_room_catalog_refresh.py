"""Fictional protected refresh. No production provider requests or DB writes."""
from datetime import datetime, timedelta, timezone
import copy
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import Room, SystemSetting
from app.services import reception_room_catalog as catalog
from app.services import reception_room_catalog_refresh as refresh
from app.services import reception_room_refresh_files as files
from app.workers import reception_room_catalog_refresh_worker as worker
from test_reception_room_catalog import product, response, config, PROPERTY

NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)


def projection(cfg, when, *, changed=False):
    return catalog.project_catalog(response(product(11,uid=2 if changed else 1),product(12)),
                                   PROPERTY,cfg,{101,102},now=when)


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(refresh,"_now",lambda:NOW)
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    cfg=config({"11":101,"12":102})
    baseline=projection(cfg,NOW-timedelta(hours=19))
    with Session(engine) as db:
        db.add_all([Room(id=101,room_no="101",name="Fictional room A",is_active=True),
                    Room(id=102,room_no="102",name="Fictional room B",is_active=True),
                    SystemSetting(key="integrations",value_json=json.dumps({"beds24":cfg})),
                    SystemSetting(key=catalog.CACHE_KEY,value_json=json.dumps(baseline))])
        db.commit()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID",PROPERTY)
        calls=[]
        def read(*args,**kwargs):
            calls.append(kwargs)
            return projection(cfg,NOW)
        monkeypatch.setattr(catalog,"read_proof",read)
        plan=refresh.prepare_plan(db,expected_property=PROPERTY,expected_physical=2,expected_virtual=0)
        assert len(calls)==1
        calls.clear()
        yield db,cfg,plan,calls
    engine.dispose()


def cache(db):
    return db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).one()


def test_disabled_or_fresh_no_provider_then_exact_due_refresh(setup,monkeypatch):
    db,cfg,plan,calls=setup
    original=cache(db).value_json
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED","false")
    assert refresh.refresh_due(db,plan,now=NOW)=="disabled"
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED","true")
    assert refresh.refresh_due(db,plan,now=NOW-timedelta(hours=2))=="fresh_skip"
    assert not calls and cache(db).value_json==original
    assert refresh.refresh_due(db,plan,now=NOW)=="refreshed"
    assert len(calls)==1
    updated=json.loads(cache(db).value_json)
    assert updated["verified_at"]==NOW.isoformat()
    assert updated["rooms"]==json.loads(original)["rooms"]
    assert db.query(SystemSetting).count()==2
    assert db.get(Room,101).name=="Fictional room A"
    assert refresh.refresh_due(db,plan,now=NOW)=="fresh_skip"
    assert len(calls)==1


def test_transient_never_extends_or_invalidates_until_original_ttl(setup,monkeypatch):
    db,cfg,plan,calls=setup
    original=cache(db).value_json
    def fail(*args,**kwargs):
        raise catalog.CatalogTransient("provider unavailable")
    monkeypatch.setattr(catalog,"read_proof",fail)
    assert refresh.refresh_due(db,plan,now=NOW)=="transient_unavailable"
    assert cache(db).value_json==original
    assert catalog.cached_room_catalog(db,PROPERTY,cfg,NOW)
    assert catalog.cached_room_catalog(db,PROPERTY,cfg,NOW+timedelta(hours=5))=={}


def test_confirmed_same_count_unit_change_holds_and_never_auto_recertifies(setup,monkeypatch):
    db,cfg,plan,calls=setup
    monkeypatch.setattr(catalog,"read_proof",lambda *args,**kwargs:projection(cfg,NOW,changed=True))
    assert refresh.refresh_due(db,plan,now=NOW)=="hold_review"
    data=json.loads(cache(db).value_json)
    assert data["invalidated_at"]==NOW.isoformat()
    positive,holds=catalog.cached_room_catalog(db,PROPERTY,cfg,NOW,include_virtual_holds=True)
    assert positive=={} and holds=={"11","12"}
    def unexpected(*args,**kwargs):
        pytest.fail("Confirmed drift must not be automatically recertified")
    monkeypatch.setattr(catalog,"read_proof",unexpected)
    assert refresh.refresh_due(db,plan,now=NOW+timedelta(hours=2))=="hold_review"


def test_map_drift_stops_before_network_and_does_not_change_mapping(setup):
    db,cfg,plan,calls=setup
    row=db.query(SystemSetting).filter_by(key="integrations").one()
    changed=config({"11":102,"12":101})
    row.value_json=json.dumps({"beds24":changed})
    db.commit()
    original=row.value_json
    assert refresh.refresh_due(db,plan,now=NOW)=="hold_review"
    assert not calls
    assert json.loads(cache(db).value_json).get("invalidated_at")
    assert row.value_json==original


def test_catalog_digest_detects_dependency_graph_change_even_if_mapping_counts_same():
    cfg=config({"11":101,"12":102,"13":103,"14":104})
    old=response(product(11),product(12,deps=(13,14),logic="allRoomsAvailable"),
                 product(13,deps=(12,14),logic="allRoomsAvailable"),
                 product(14,deps=(12,13),logic="allRoomsAvailable"))
    new=response(product(11),product(12,deps=(14,),logic="allRoomsAvailable"),
                 product(13,deps=(14,),logic="allRoomsAvailable"),
                 product(14,deps=(12,13),logic="allRoomsAvailable"))
    args=dict(virtual_rooms=("14",),dependency_physical_rooms=("12","13"),now=NOW)
    a=catalog.project_catalog(old,PROPERTY,cfg,{101,102,103,104},**args)
    b=catalog.project_catalog(new,PROPERTY,cfg,{101,102,103,104},**args)
    assert a["rooms"]==b["rooms"]
    assert a["catalog_fingerprint"]!=b["catalog_fingerprint"]
    assert "Fictional" not in a["catalog_fingerprint"]


def test_concurrent_operator_update_wins_compare_and_set(setup,monkeypatch):
    db,cfg,plan,calls=setup
    newer=projection(cfg,NOW+timedelta(minutes=1))
    def concurrent(*args,**kwargs):
        cache(db).value_json=json.dumps(newer)
        db.commit()
        return projection(cfg,NOW)
    monkeypatch.setattr(catalog,"read_proof",concurrent)
    assert refresh.refresh_due(db,plan,now=NOW)=="superseded"
    assert json.loads(cache(db).value_json)["verified_at"]==newer["verified_at"]


def test_unrelated_new_operator_certificate_not_invalidated(setup):
    db,cfg,plan,calls=setup
    cache(db).value_json=json.dumps(projection(cfg,NOW,changed=True))
    db.commit()
    original=cache(db).value_json
    assert refresh.refresh_due(db,plan,now=NOW)=="hold_review"
    assert not calls and cache(db).value_json==original


def test_root_owned_plan_and_lock_fail_closed_without_real_root(tmp_path,setup):
    _,_,plan,_=setup
    rootlike=tmp_path/"approved"
    rootlike.mkdir(mode=0o750)
    rootlike.chmod(0o750)
    file=rootlike/"approved.json"
    file.write_text(json.dumps(plan))
    file.chmod(0o640)
    # Synthetic local owner only; production always uses uid 0.
    assert files.load_approved_plan(file,owner=os.getuid(),group=os.getgid())==plan
    file.chmod(0o660)
    with pytest.raises(refresh.RefreshUnavailable):
        files.load_approved_plan(file,owner=os.getuid(),group=os.getgid())
    file.chmod(0o640)
    alias=rootlike/"link.json"
    alias.symlink_to(file)
    with pytest.raises(refresh.RefreshUnavailable):
        files.load_approved_plan(alias,owner=os.getuid(),group=os.getgid())
    runtime=tmp_path/"runtime"
    runtime.mkdir(mode=0o700)
    lock=runtime/"refresh.lock"
    with files.refresh_lock(lock) as first:
        assert first
        with files.refresh_lock(lock) as second:
            assert not second
    with files.refresh_lock(lock) as later:
        assert later


def test_worker_default_off_and_nonblocking_lock_no_plan_or_provider(monkeypatch):
    monkeypatch.delenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED",raising=False)
    def unexpected(*args,**kwargs):
        pytest.fail("Default-off worker must not open approved plan, DB or provider")
    monkeypatch.setattr(worker,"load_approved_plan",unexpected)
    monkeypatch.setattr(worker,"SessionLocal",unexpected)
    assert worker.main()==0


def test_release_does_not_install_or_enable_new_timer():
    root=Path(__file__).resolve().parents[2]
    deploy=(root/"scripts/release/activate-release.sh").read_text()
    assert "accounting-room-catalog-refresh" not in deploy
    unit=(root/"deploy/systemd/accounting-room-catalog-refresh.service").read_text()
    assert "User=hiddenoasis" in unit and "RuntimeDirectoryMode=0700" in unit
    assert "NoNewPrivileges=true" in unit and "ProtectSystem=strict" in unit
    assert "beds24_cancellation_reconcile_worker" not in unit
    assert "ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED=false" in (root/".env.production.example").read_text()


def test_expired_but_unchanged_approved_proof_can_refresh(setup):
    db,cfg,plan,calls=setup
    previous=json.loads(cache(db).value_json)
    previous["verified_at"]=(NOW-timedelta(hours=25)).isoformat()
    cache(db).value_json=json.dumps(previous)
    db.commit()
    assert catalog.cached_room_catalog(db,PROPERTY,cfg,NOW)=={}
    assert refresh.refresh_due(db,plan,now=NOW)=="refreshed"
    assert len(calls)==1 and catalog.cached_room_catalog(db,PROPERTY,cfg,NOW)


def test_approval_requires_root_and_root_owned_file(tmp_path, setup, monkeypatch):
    _,_,plan,_=setup
    path=tmp_path/"approval.json"
    path.write_text(json.dumps(plan))
    path.chmod(0o640)
    # A regular user cannot install a root approval, regardless of the plan.
    monkeypatch.setattr(files.os,"geteuid",lambda:1000)
    with pytest.raises(refresh.RefreshUnavailable,match="authorized root"):
        files.install_approved_plan(plan,group=os.getgid(),path=path)
    # The production ownership rule rejects non-root synthetic approval files.
    with pytest.raises(refresh.RefreshUnavailable):
        files.load_approved_plan(path,owner=0,group=os.getgid())
    assert json.loads(path.read_text())==plan


def test_unsupported_graph_cannot_be_unattended_approved():
    cfg=config({"11":101,"12":102})
    unsupported=product(12)
    unsupported["dependencies"]["includeBookingsRoomId1"]=11
    proof=catalog.project_catalog(response(product(11),unsupported),PROPERTY,cfg,{101,102},now=NOW)
    assert set(proof["rooms"])=={"11"}
    assert proof["catalog_fingerprint"] is None


@pytest.mark.parametrize("hold_offset_seconds", [0, -90])
def test_manual_provider_read_started_before_later_hold_cannot_clear_it(tmp_path, monkeypatch, hold_offset_seconds):
    """Interleaved real DB sessions: later hold wins old manual provider read."""
    engine = create_engine(f"sqlite:///{tmp_path / 'catalog.sqlite'}")
    Base.metadata.create_all(engine)
    cfg = config({"11":101,"12":102})
    baseline = projection(cfg, NOW-timedelta(hours=19))
    clock = {"now": NOW-timedelta(minutes=3)}
    worker_started = NOW-timedelta(minutes=2)
    hold_time = NOW+timedelta(seconds=hold_offset_seconds)

    class ControlledDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"]

    monkeypatch.setattr(catalog, "datetime", ControlledDateTime)
    monkeypatch.setattr(refresh, "_now", lambda: clock["now"])
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED", "true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED", "true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED", "true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", PROPERTY)

    with Session(engine) as db:
        db.add_all([Room(id=101,room_no="101",name="Fictional A",is_active=True),
                    Room(id=102,room_no="102",name="Fictional B",is_active=True),
                    SystemSetting(key="integrations",value_json=json.dumps({"beds24":cfg})),
                    SystemSetting(key=catalog.CACHE_KEY,value_json=json.dumps(baseline))])
        db.commit()
        monkeypatch.setattr(catalog, "_get", lambda *args: response(product(11),product(12)))
        plan = refresh.prepare_plan(db,expected_property=PROPERTY,expected_physical=2,expected_virtual=0)
        db.rollback()
        clock["now"] = NOW-timedelta(minutes=1)

        def interleave(*args):
            # Worker started earlier than the manual read but only confirms
            # changed provider evidence and commits the hold after it starts.
            # The second parameter simulates wall-clock rollback, so the
            # changed marker, not just timestamp comparison, must win.
            clock["now"] = hold_time
            with Session(engine) as other, monkeypatch.context() as mp:
                mp.setattr(catalog, "read_proof", lambda *a, **kw: projection(cfg, hold_time, changed=True))
                assert refresh.refresh_due(other, plan, now=worker_started) == "hold_review"
            return response(product(11),product(12))

        monkeypatch.setattr(catalog, "_get", interleave)
        with pytest.raises(catalog.CatalogUnavailable, match="newer room catalog hold"):
            catalog.capture(db, expected_property=PROPERTY, apply=True,
                            expected_physical=2, expected_virtual=0)
        db.rollback()
        assert json.loads(cache(db).value_json)["invalidated_at"] == hold_time.isoformat()
        # Equal timestamp remains held, not an invented ordering.
        monkeypatch.setattr(catalog, "_get", lambda *args: response(product(11),product(12)))
        with pytest.raises(catalog.CatalogUnavailable, match="newer room catalog hold"):
            catalog.capture(db, expected_property=PROPERTY, apply=True,
                            expected_physical=2, expected_virtual=0)
        db.rollback()
        # A genuinely new explicit manual verification may clear the hold.
        clock["now"] = hold_time+timedelta(seconds=1)
        result = catalog.capture(db, expected_property=PROPERTY, apply=True,
                                 expected_physical=2, expected_virtual=0)
        assert result["cached"] is True
        fresh = json.loads(cache(db).value_json)
        assert fresh["verified_at"] == clock["now"].isoformat()
        assert "invalidated_at" not in fresh
    engine.dispose()
