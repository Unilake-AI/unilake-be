"""Smoke-test registered statistics handlers against configured DB, without writes or PII output."""
from __future__ import annotations

import asyncio
import inspect
import json
import warnings

from sqlalchemy import select, text
from sqlalchemy.exc import SAWarning

from app.infra.db.session import async_session_factory, engine
from app.modules.manager import stats_router as manager
from app.modules.manager.access import ManagerAccess
from app.modules.manager.schemas import ManagerContext
from app.modules.staff import stats_router as staff
from app.modules.users.models import Department
from app.modules.viewer import stats_router as viewer
from app.modules.viewer.schemas import ViewerContext


async def main():
    warnings.simplefilter("error", SAWarning)
    async with async_session_factory() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        departments = dict((await db.execute(select(Department.department_code, Department.department_id))).all())
        await db.rollback()
    for module in (manager, staff, viewer):
        for route in module.router.routes:
            endpoint = route.endpoint
            domain = next((d for d in ("academic", "admissions", "hr") if d in route.path), None)
            kwargs = {}
            for name, _parameter in inspect.signature(endpoint).parameters.items():
                if name == "filters":
                    from typing import get_args, get_type_hints
                    kwargs[name] = get_args(get_type_hints(endpoint, include_extras=True)[name])[0]()
            role = (domain or "academic").upper() + ("_MANAGER" if module is manager else "_STAFF")
            code = {"academic": "PDT", "admissions": "PTS", "hr": "PNS"}.get(domain)
            if module is manager:
                kwargs["manager"] = ManagerAccess(ManagerContext(user_id=1, roles=[role], domains=[], departments=[], default_domain=domain, note="Read-only smoke test"), ((domain, departments[code]),))
            elif module is staff:
                # The smoke test targets repository SQL; access checks have separate API tests.
                kwargs["user"] = {"sub": "1", "roles": ["DATA_ADMIN"]}
            else:
                kwargs["_viewer"] = ViewerContext(user_id=1, roles=["VIEWER"], domains=[])
            async with async_session_factory() as db:
                await db.execute(text("SET TRANSACTION READ ONLY"))
                await db.execute(text("SET LOCAL statement_timeout = '8s'"))
                try:
                    result = await endpoint(db=db, **kwargs)
                    print(json.dumps({"path": route.path, "ok": True, "state": result.availability_status}))
                except Exception as exc:
                    # Never print SQL parameters, connection strings, or returned personal rows.
                    print(json.dumps({"path": route.path, "ok": False, "error": type(exc).__name__, "detail": str(exc).split("[SQL:")[0][:700]}))
                finally:
                    await db.rollback()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
