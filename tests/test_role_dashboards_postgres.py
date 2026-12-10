"""Synthetic PostgreSQL acceptance; explicit isolated test URL only, all inserts rolled back."""
from __future__ import annotations

import os
from datetime import date
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.exceptions import AppException
from app.modules.dashboard.role_catalog import REPORTS
from app.modules.dashboard.role_schemas import RoleDashboardFilters
from app.repositories import role_dashboard_repo as repo

pytestmark = pytest.mark.skipif(not os.getenv("DASHBOARD_TEST_URL"), reason="Explicit isolated PostgreSQL test URL required")


@pytest_asyncio.fixture
async def fixture_db():
    url = make_url(os.environ["DASHBOARD_TEST_URL"])
    assert url.host in {"localhost","127.0.0.1"}
    assert url.database.startswith("dashboard_test")
    engine = create_async_engine(url)
    async with AsyncSession(engine) as db:
        async def insert(table, values, key):
            names = list(values)
            # All identifiers below are constants controlled by this fixture.
            sql = f"INSERT INTO app.{table} ({','.join(names)}) VALUES ({','.join(':'+n for n in names)}) RETURNING {key}"
            return (await db.execute(text(sql),values)).scalar_one()
        suffix=uuid4().hex[:10]
        depts={r[0]:r[1] for r in (await db.execute(text("SELECT department_code,department_id FROM app.department"))).all()}
        src=await insert("source_system",{"source_code": "DASH_"+suffix,"source_name": "Synthetic dashboard test","source_type": "UPLOAD"},"source_system_id")
        layer=await insert("data_layer",{"layer_code": suffix,"layer_name": "Test"},"data_layer_id")
        datasets={}
        jobs={}
        for domain,code in (("academic","PDT"),("admissions","PTS"),("hr","PNS")):
            ds=await insert("dataset",{"dataset_code": domain+suffix,"dataset_name": "Synthetic "+domain,"domain": domain,"source_system_id": src,"data_layer_id": layer,"owner_department_id": depts[code],"status": "ACTIVE"},"dataset_id")
            datasets[domain]=ds
            scope=domain+suffix
            snap=str(uuid4())
            job=str(uuid4())
            jobs[domain]=job
            await insert("gold_scope",{"scope": scope,"dataset_id": ds,"domain": domain,"silver_snapshot_id": snap},"scope")
            await insert("gold_job",{"job_id": job,"scope": scope,"dataset_id": ds,"domain": domain,"generation": 1,"silver_snapshot_id": snap,"status": "SUCCEEDED"},"job_id")
            await db.execute(text("UPDATE app.gold_scope SET active_job_id=:job WHERE scope=:scope"),{"job": job,"scope": scope})
        async def identity(domain,entity,key,value,extra=""):
            await db.execute(text("INSERT INTO app.gold_record_identity(namespace,entity,source_key,target_key,target_fingerprint,last_gold_job_id) VALUES(:ns,:entity,:source,jsonb_build_object(CAST(:key AS text),CAST(:value AS text)),:fp,:job)"),{"ns": str(src)+extra,"entity": entity,"source": str(value),"key": key,"value": str(value),"fp": uuid4().hex,"job": jobs[domain]})
        fac=await insert("faculty",{"faculty_code": "F"+suffix,"faculty_name": "Synthetic faculty","faculty_type": "Faculty"},"faculty_id")
        major=await insert("major",{"major_code": "M"+suffix,"major_name": "Synthetic major","faculty_id": fac},"major_id")
        program=await insert("program",{"program_code": "P"+suffix,"program_name": "Synthetic program","major_id": major,"degree_level": "BACHELOR"},"program_id")
        year=await insert("admission_year",{"year_label": suffix,"start_date": date(2026,1,1),"end_date": date(2026,12,31),"status": "OPEN"},"admission_year_id")
        method=await insert("admission_method",{"method_code": "A"+suffix,"method_name": "Synthetic method","max_score": 30},"admission_method_id")
        applicant=await insert("applicant",{"full_name": "Synthetic applicant"},"applicant_id")
        admission=await insert("admission",{"applicant_id": applicant,"program_id": program,"admission_year_id": year,"admission_method_id": method,"preference_rank": 1,"admission_status": "ACCEPTED","enrollment_status": "PENDING","application_date": date(2026,1,1)},"admission_id")
        await identity("admissions","applicant","applicant_id",applicant)
        await identity("admissions","admission","admission_id",admission)
        await identity("admissions","admission","admission_id",admission,"DUPLICATE")
        position=await insert("position",{"position_code": "PO"+suffix,"position_name": "Synthetic position"},"position_id")
        for i in range(2):
            employee=await insert("employee",{"employee_code": f"E{i}"+suffix,"full_name": "Synthetic employee","employee_status": "ACTIVE"},"employee_id")
            await identity("hr","employee","employee_id",employee)
            if i==0:
                # A finished assignment: assignment data exists, but nobody is currently assigned.
                await insert("assignment",{"employee_id": employee,"department_id": depts["PNS"],"position_id": position,"start_date": date(2020,1,1),"end_date": date(2020,12,31),"assignment_status": "ACTIVE"},"assignment_id")
        semester=await insert("semester",{"semester_code": "S"+suffix,"academic_year": "2026-2027","start_date": date(2026,8,1),"end_date": date(2026,12,31),"status": "ACTIVE"},"semester_id")
        course=await insert("course",{"course_code": "C"+suffix,"course_name": "Synthetic course","credit_hours": 3},"course_id")
        cls=await insert('"class"',{"class_code": "L"+suffix,"course_id": course,"semester_id": semester,"max_capacity": 2,"class_status": "Open"},"class_id")
        await identity("academic","class","class_id",cls)
        for i,(score,letter,status) in enumerate(((8,"A","REGISTERED"),(0,"F","REGISTERED"),(None,None,"REGISTERED"),(5,"X","REGISTERED"),(9,"A","WITHDRAWN"))):
            student=await insert("student",{"student_code": f"S{i}"+suffix,"full_name": "Synthetic student","program_id": program,"admission_year_id": year,"student_status": "Active"},"student_id")
            await identity("academic","student","student_id",student)
            enrollment=await insert("enrollment",{"student_id": student,"class_id": cls,"enrollment_date": date(2026,8,1),"enrollment_status": status},"enrollment_id")
            await identity("academic","enrollment","enrollment_id",enrollment)
            if score is not None:
                await insert("enrollment_grade",{"enrollment_id": enrollment,"total_score": score,"letter_grade": letter},"enrollment_grade_id")
        try:
            yield db,{"datasets": datasets,"depts": depts,"namespace": str(src),"suffix": suffix}
        finally:
            await db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_all_35_queries_execute_and_business_invariants(fixture_db):
    db,ctx=fixture_db
    failures=[]
    outputs={}
    for (audience,domain), reports in REPORTS.items():
        for report in reports:
            role="VIEWER" if audience=="viewer" else f"{domain.upper()}_{audience.upper()}"
            departments=None if audience=="viewer" else (ctx["depts"][{"academic":"PDT","admissions":"PTS","hr":"PNS"}[domain]],)
            filters=RoleDashboardFilters() if audience=="viewer" else RoleDashboardFilters(dataset_id=ctx["datasets"][domain])
            try:
                async with db.begin_nested():
                    result=await repo.read(db,audience=audience,domain=domain,report=report,role=role,departments=departments,filters=filters)
                    outputs[audience,domain,report]=result
                    result.model_dump_json()
            except Exception as exc:
                failures.append((audience,domain,report,type(exc).__name__,str(exc).split("[SQL:")[0][:200]))
    assert not failures,failures
    def kpis(a,d,r):
        return {k.key:k.value for k in outputs[a,d,r].kpis}
    adm=kpis("staff","admissions","overview")
    assert adm["applications"]==1
    assert adm["applicants"]==1
    academic=kpis("manager","academic","learning-outcomes")
    assert academic["ungraded"]==1
    assert academic["unclassified_graded"]==1
    assert academic["grade_completion_rate"]==75
    assert academic["pass_rate"]==50
    hr=kpis("staff","hr","overview")
    assert hr["employees"]==2
    assert hr["unassigned"]==2
    assert hr["incomplete"]==2
    missing={p.key: p.value for p in outputs["staff","hr","profile-completeness"].charts[0].items}
    assert missing=={"missing_email": 2,"missing_phone": 2,"missing_birth_date": 2}
    # No qualification records at all: coverage is not evaluated rather than reported as 0%.
    qualification=kpis("staff","hr","qualification-coverage")
    assert qualification["with_qualification"]==0
    assert qualification["qualification_coverage"] is None
    assert kpis("viewer","university","overview")["unique_people"] is None
    classes=outputs["staff","academic","section-readiness"]
    assert classes.items[0]["enrolled"]==4
    assert classes.items[0]["over_capacity"] is True


@pytest.mark.asyncio
async def test_unassigned_not_evaluated_without_assignment_data(fixture_db):
    db,ctx=fixture_db
    async with db.begin_nested() as savepoint:
        await db.execute(text("DELETE FROM app.assignment WHERE employee_id IN (SELECT employee_id FROM app.employee WHERE employee_code LIKE :pattern)"),{"pattern": "E%"+ctx["suffix"]})
        result=await repo.read(db,audience="manager",domain="hr",report="overview",role="HR_MANAGER",departments=(ctx["depts"]["PNS"],),filters=RoleDashboardFilters(dataset_id=ctx["datasets"]["hr"]))
        await savepoint.rollback()
    unassigned=next(k for k in result.kpis if k.key=="unassigned")
    assert unassigned.value is None
    assert unassigned.availability_status=="NOT_EVALUATED"
    assert result.charts[0].availability_status=="NOT_EVALUATED"


@pytest.mark.asyncio
async def test_cross_department_dataset_and_period_filters(fixture_db):
    db,ctx=fixture_db
    with pytest.raises(AppException) as exc:
        await repo.read(db,audience="staff",domain="hr",report="overview",role="HR_STAFF",departments=(ctx["depts"]["PNS"],),filters=RoleDashboardFilters(dataset_id=ctx["datasets"]["academic"]))
    assert exc.value.status_code==404
    with pytest.raises(AppException) as exc:
        await repo.read(db,audience="manager",domain="academic",report="overview",role="ACADEMIC_MANAGER",departments=(ctx["depts"]["PDT"],),filters=RoleDashboardFilters(dataset_id=ctx["datasets"]["academic"],academic_year="wrong",semester_code="wrong"))
    assert exc.value.status_code==422


@pytest.mark.asyncio
async def test_existing_statistics_execute_with_nonempty_sources(fixture_db, monkeypatch):
    """Catch SQL errors which empty-source early returns and mocks cannot detect."""
    from typing import get_args, get_type_hints
    from unittest.mock import AsyncMock

    from app.modules.manager import stats_router as manager
    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.schemas import ManagerContext
    from app.modules.staff import stats_router as staff
    from app.modules.viewer import stats_router as viewer
    from app.modules.viewer.schemas import ViewerContext
    from app.repositories import staff_business_repo

    db, ctx = fixture_db
    monkeypatch.setattr(staff_business_repo, "namespace_for", AsyncMock(return_value=ctx["namespace"]))
    failures=[]
    for module in (manager, staff, viewer):
        for route in module.router.routes:
            domain=next((d for d in ("academic","admissions","hr") if d in route.path), None)
            kwargs={}
            hints=get_type_hints(route.endpoint,include_extras=True)
            if "filters" in hints:
                cls=get_args(hints["filters"])[0]
                kwargs["filters"]=cls(**({"dataset_id":ctx["datasets"][domain]} if domain else {}))
            if module is manager:
                code={"academic":"PDT","admissions":"PTS","hr":"PNS"}[domain]
                role=f"{domain.upper()}_MANAGER"
                kwargs["manager"]=ManagerAccess(ManagerContext(user_id=1,roles=[role],domains=[],departments=[],default_domain=domain,note="Synthetic SQL acceptance"),((domain,ctx["depts"][code]),))
            elif module is staff:
                kwargs["user"]={"sub":"1","roles":["DATA_ADMIN"]}
            else:
                kwargs["_viewer"]=ViewerContext(user_id=1,roles=["VIEWER"],domains=[])
            try:
                async with db.begin_nested():
                    result=await route.endpoint(db=db,**kwargs)
                    result.model_dump_json()
            except Exception as exc:
                failures.append((route.path,type(exc).__name__,str(exc).split("[SQL:")[0][:200]))
    assert not failures,failures


@pytest.mark.asyncio
async def test_manager_admissions_scope_uses_pipeline_identity_namespace(fixture_db):
    """Identities are namespaced by str(source_system_id); a source_code lookup finds nothing."""
    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.schemas import ManagerContext
    from app.modules.manager.stats_schemas import AdmissionsStatsFilters
    from app.repositories import manager_admissions_stats_repo

    db,ctx=fixture_db
    access=ManagerAccess(ManagerContext(user_id=1,roles=["ADMISSIONS_MANAGER"],domains=[],departments=[],default_domain="admissions",note="Synthetic namespace check"),(("admissions",ctx["depts"]["PTS"]),))
    result=await manager_admissions_stats_repo.admissions_funnel(db,access,AdmissionsStatsFilters(dataset_id=ctx["datasets"]["admissions"]))
    kpis={k.key:k.value for k in result.kpis}
    assert kpis["total_applications"]==1
    assert kpis["unique_applicants"]==1


@pytest.mark.asyncio
async def test_viewer_headlines_count_each_published_record_once(fixture_db):
    """The admission carries two identities (two publishing sources) and is counted once."""
    from app.modules.viewer.stats_schemas import ViewerStatsFilters
    from app.repositories import viewer_stats_repo

    db,ctx=fixture_db
    expected={"academic": {"students": 5,"enrollments": 5,"classes": 1},"admissions": {"applicants": 1,"applications": 1},"hr": {"employees": 2}}
    for domain,counts in expected.items():
        result=await repo.read(db,audience="viewer",domain="university",report=domain,role="VIEWER",departments=None,filters=RoleDashboardFilters(dataset_id=ctx["datasets"][domain]))
        kpis={k.key:k.value for k in result.kpis}
        for key,value in counts.items():
            assert kpis[key]==value,(domain,key)
    admissions=await viewer_stats_repo.viewer_admissions_summary(db,ViewerStatsFilters(dataset_id=ctx["datasets"]["admissions"]))
    assert {k.key:k.value for k in admissions.kpis}=={"gold_distinct_applicants": 1,"gold_registrations": 1}
    hr=await viewer_stats_repo.viewer_hr_summary(db,ViewerStatsFilters(dataset_id=ctx["datasets"]["hr"]))
    hr_kpis={k.key:k.value for k in hr.kpis}
    assert hr_kpis["gold_employees"]==2
    assert hr_kpis["gold_assignments"]==0  # assignment data exists, none current


@pytest.mark.asyncio
async def test_stats_gaps_are_not_evaluated_and_split_by_field(fixture_db):
    """Missing source data is reported as not evaluated, never as a 100% finding."""
    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.schemas import ManagerContext
    from app.modules.manager.stats_schemas import AdmissionsStatsFilters
    from app.modules.staff.stats_schemas import StaffHRStatsFilters
    from app.repositories import manager_admissions_stats_repo, staff_hr_stats_repo

    db,ctx=fixture_db
    pns=(ctx["depts"]["PNS"],)
    hr_filters=StaffHRStatsFilters(dataset_id=ctx["datasets"]["hr"])
    def cards(result):
        return {k.key:k for k in result.kpis}

    overview=cards(await staff_hr_stats_repo.hr_staff_overview(db,pns,hr_filters))
    # A finished assignment exists, so "no current assignment" is evaluated: both employees.
    assert overview["active_without_assignment"].value==2
    assert overview["incomplete_hr_profiles"].note=="Thiếu email: 2; điện thoại: 2; ngày sinh: 2."
    completeness=cards(await staff_hr_stats_repo.hr_staff_profile_completeness(db,pns,hr_filters))
    assert completeness["employees_without_qualification"].value is None
    assert completeness["employees_without_qualification"].availability_status=="NOT_EVALUATED"

    async with db.begin_nested() as savepoint:
        await db.execute(text("DELETE FROM app.assignment WHERE employee_id IN (SELECT employee_id FROM app.employee WHERE employee_code LIKE :pattern)"),{"pattern": "E%"+ctx["suffix"]})
        without=cards(await staff_hr_stats_repo.hr_staff_overview(db,pns,hr_filters))
        await savepoint.rollback()
    assert without["active_without_assignment"].value is None
    assert without["active_without_assignment"].availability_status=="NOT_EVALUATED"

    access=ManagerAccess(ManagerContext(user_id=1,roles=["ADMISSIONS_MANAGER"],domains=[],departments=[],default_domain="admissions",note="Synthetic geography check"),(("admissions",ctx["depts"]["PTS"]),))
    geography=cards(await manager_admissions_stats_repo.admissions_geography_demographics(db,access,AdmissionsStatsFilters(dataset_id=ctx["datasets"]["admissions"])))
    assert geography["top_province_applicants"].value is None  # only the "not updated" bucket
    assert geography["top_province_applicants"].availability_status=="NOT_EVALUATED"
    assert geography["provinces_covered"].note=="1 thí sinh chưa cập nhật tỉnh/thành."
