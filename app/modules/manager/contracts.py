"""Manager services and dependencies exposed to other application modules."""

from __future__ import annotations

from app.modules.manager import ai as ai
from app.modules.manager import business_sql as business_sql
from app.modules.manager import decisions as decisions
from app.modules.manager import history as history
from app.modules.manager import period_comparison as period_comparison
from app.modules.manager import semester_comparison as semester_comparison
from app.modules.manager.dependencies import DB as DB
from app.modules.manager.dependencies import Manager as Manager
from app.modules.manager.dependencies import QueryReader as QueryReader
from app.modules.manager.report_exports import excel as excel
from app.modules.manager.report_exports import pdf as pdf
from app.modules.manager.schemas import Domain as Domain
from app.modules.manager.schemas import ReportFilters as ReportFilters
