"""Department indicators backed by the same scoped projections as Staff drill-downs."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, literal, select, union_all

from app.core.roles import DATA_WRITE_ROLES, UPLOAD_STAFF_DOMAINS
from app.modules.datasources.models import Dataset, SourceSystem
from app.modules.users import models as m
from app.repositories import staff_admissions_analytics as admissions
from app.repositories import staff_business_repo as business


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    entity: str
    unit: str
    definition: str
    subset: str | None = None


METRICS = {
    "hr": (
        Metric(
            "employees", "Tổng số nhân viên", "employees", "người", "Mỗi mã nhân viên tính một lần."
        ),
        Metric(
            "working",
            "Đang công tác",
            "employees",
            "người",
            "Hồ sơ có trạng thái đang công tác.",
            "working",
        ),
        Metric(
            "lecturers",
            "Giảng viên",
            "lecturers",
            "người",
            "Nhân viên có hồ sơ giảng viên. Một giảng viên có thể đã được tính trong tổng nhân viên.",
        ),
        Metric(
            "departed",
            "Đã nghỉ việc hoặc nghỉ hưu",
            "employees",
            "người",
            "Hồ sơ đã thôi việc hoặc nghỉ hưu.",
            "departed",
        ),
        Metric("positions", "Chức vụ", "positions", "chức vụ", "Mỗi mã chức vụ tính một lần."),
        Metric(
            "assignments",
            "Phân công hiện hành",
            "assignments",
            "phân công",
            "Phân công đang hiệu lực theo ngày tại Việt Nam.",
            "current",
        ),
    ),
    "academic": (
        Metric(
            "students", "Tổng số sinh viên", "students", "người", "Mỗi mã sinh viên tính một lần."
        ),
        Metric("faculties", "Khoa", "faculties", "khoa", "Mỗi mã khoa tính một lần."),
        Metric("majors", "Ngành đào tạo", "majors", "ngành", "Mỗi mã ngành tính một lần."),
        Metric(
            "programs",
            "Chương trình đào tạo",
            "programs",
            "chương trình",
            "Mỗi mã chương trình tính một lần.",
        ),
        Metric(
            "courses",
            "Học phần",
            "courses",
            "học phần",
            "Mỗi mã học phần trong danh mục tính một lần.",
        ),
        Metric("classes", "Lớp học phần", "classes", "lớp", "Mỗi mã lớp học phần tính một lần."),
        Metric(
            "enrollments",
            "Lượt đăng ký học phần",
            "enrollments",
            "lượt",
            "Mỗi cặp sinh viên và lớp học phần tính một lần.",
        ),
        Metric(
            "missing-grade",
            "Thiếu điểm tổng kết",
            "enrollments",
            "lượt",
            "Đăng ký đã hoàn thành hoặc còn hiệu lực trong lớp đã kết thúc, chưa có điểm tổng kết.",
            "missing-grade",
        ),
    ),
    "admissions": (
        Metric(
            "applicants",
            "Thí sinh duy nhất",
            "applicants",
            "người",
            "Mỗi thí sinh trong nguồn được tính một lần. Khi lọc hồ sơ, chỉ tính thí sinh có ít nhất một hồ sơ khớp.",
        ),
        Metric(
            "applications",
            "Hồ sơ xét tuyển",
            "applications",
            "hồ sơ",
            "Mỗi tổ hợp thí sinh, chương trình, năm và phương thức được tính một lần.",
        ),
        Metric(
            "decided",
            "Đã có kết quả cuối",
            "applications",
            "hồ sơ",
            "Hồ sơ trúng tuyển hoặc không trúng tuyển.",
            "decided",
        ),
        Metric(
            "pending-result",
            "Chưa có kết quả cuối",
            "applications",
            "hồ sơ",
            "Hồ sơ đã đăng ký hoặc trong danh sách chờ.",
            "pending-result",
        ),
        Metric(
            "accepted",
            "Trúng tuyển",
            "applications",
            "hồ sơ",
            "Hồ sơ có kết quả trúng tuyển.",
            "accepted",
        ),
        Metric(
            "rejected",
            "Không trúng tuyển",
            "applications",
            "hồ sơ",
            "Hồ sơ có kết quả không trúng tuyển.",
            "rejected",
        ),
        Metric(
            "confirmed",
            "Đã xác nhận nhập học",
            "applications",
            "hồ sơ",
            "Hồ sơ trúng tuyển đã xác nhận nhập học.",
            "confirmed",
        ),
        Metric(
            "pending-confirmation",
            "Đang chờ xác nhận",
            "applications",
            "hồ sơ",
            "Hồ sơ trúng tuyển đang chờ xác nhận nhập học.",
            "pending-confirmation",
        ),
    ),
}

FILTER_OPTIONS = {
    "hr": {
        "department_code": ("Đơn vị", "assignments", "department_name"),
        "position_code": ("Chức vụ", "positions", "position_name"),
        "employee_status": ("Trạng thái công tác", "employees", "employee_status"),
    },
    "academic": {
        "academic_year": ("Năm học", "classes", "academic_year"),
        "semester_code": ("Học kỳ", "classes", "semester_code"),
        "faculty_code": ("Khoa", "faculties", "faculty_name"),
        "major_code": ("Ngành", "majors", "major_name"),
        "year_label": ("Khóa tuyển sinh", "students", "year_label"),
    },
    "admissions": {
        "year_label": ("Năm tuyển sinh", "applications", "year_label"),
        "major_code": ("Ngành xét tuyển", "applications", "major_name"),
        "method_code": ("Phương thức xét tuyển", "applications", "method_name"),
        "admission_status": ("Trạng thái hồ sơ", "applications", "admission_status"),
    },
}

GROUPS = {
    "hr": (
        (
            "Nhân sự theo trạng thái công tác",
            "employees",
            "employee_status",
            "employee_status",
            "người",
        ),
        (
            "Nhân sự theo chức vụ hiện hành",
            "assignments",
            "position_code",
            "position_name",
            "người",
        ),
        (
            "Nhân sự theo đơn vị hiện hành",
            "assignments",
            "department_code",
            "department_name",
            "người",
        ),
        (
            "Bằng cấp theo loại trình độ",
            "employee-qualifications",
            "qualification_type",
            "qualification_type",
            "bằng cấp",
        ),
    ),
    "academic": (
        ("Sinh viên theo khoa", "students", "faculty_code", "faculty_name", "người"),
        ("Sinh viên theo ngành", "students", "major_code", "major_name", "người"),
        ("Lớp học phần theo học kỳ", "classes", "semester_code", "semester_code", "lớp"),
    ),
    "admissions": (
        (
            "Tiến độ hồ sơ xét tuyển",
            "applications",
            "admission_status",
            "admission_status",
            "hồ sơ",
        ),
    ),
}
SUBSET_GROUPS = {
    "academic": (
        (
            "Điểm tổng kết của đăng ký đến hạn",
            "enrollments",
            "lượt",
            (
                ("recorded-grade", "Đã có điểm tổng kết"),
                ("missing-grade", "Thiếu điểm tổng kết"),
            ),
        ),
        (
            "Phân công giảng dạy",
            "classes",
            "lớp",
            (
                ("assigned", "Đã có phân công"),
                ("missing-teacher", "Lớp đã triển khai, thiếu giảng viên"),
            ),
        ),
    ),
    "admissions": (
        (
            "Kết quả xét tuyển đã chốt",
            "applications",
            "hồ sơ",
            (
                ("accepted", "Trúng tuyển"),
                ("rejected", "Không trúng tuyển"),
            ),
        ),
        (
            "Xác nhận của hồ sơ trúng tuyển",
            "applications",
            "hồ sơ",
            (
                ("confirmed", "Đã xác nhận"),
                ("pending-confirmation", "Đang chờ"),
                ("declined", "Từ chối"),
            ),
        ),
    ),
}
TASKS = {
    "academic": (
        (
            "Thiếu điểm tổng kết",
            "enrollments",
            "missing-grade",
            "Rà soát đăng ký đã đến hạn cập nhật kết quả.",
            "lượt",
        ),
        (
            "Lớp thiếu giảng viên",
            "classes",
            "missing-teacher",
            "Kiểm tra phân công của lớp đã triển khai.",
            "lớp",
        ),
    ),
    "admissions": (
        (
            "Hồ sơ chưa có kết quả cuối",
            "applications",
            "pending-result",
            "Kiểm tra hồ sơ đang xử lý.",
            "hồ sơ",
        ),
        (
            "Hồ sơ đang chờ xác nhận nhập học",
            "applications",
            "pending-confirmation",
            "Kiểm tra danh sách trúng tuyển đang chờ xác nhận.",
            "hồ sơ",
        ),
    ),
}


async def read_dashboard(db, user, filters, requested_domain=None):
    roles = set(user["roles"])
    domains = {domain for role, domain in UPLOAD_STAFF_DOMAINS.items() if role in roles}
    if not roles.isdisjoint(DATA_WRITE_ROLES):
        domains = set(METRICS)
    domain = requested_domain or (next(iter(domains)) if len(domains) == 1 else None)
    if domain not in domains:
        raise business.missing()
    departments = await business.scope(db, user, domain)

    sources = []
    namespace = None
    dataset_id = filters.dataset_id
    if domain == "admissions":
        source_query = (
            select(
                func.min(Dataset.dataset_id).label("value"), SourceSystem.source_name.label("label")
            )
            .join(SourceSystem, SourceSystem.source_system_id == Dataset.source_system_id)
            .where(Dataset.domain == domain, Dataset.status == "ACTIVE", SourceSystem.is_active)
            .group_by(SourceSystem.source_system_id, SourceSystem.source_name)
            .order_by(SourceSystem.source_name, SourceSystem.source_system_id)
        )
        if departments is not None:
            source_query = source_query.where(Dataset.owner_department_id.in_(departments))
        sources = [dict(row) for row in (await db.execute(source_query)).mappings()]
        dataset_id = dataset_id or (sources[0]["value"] if sources else None)
        if dataset_id is not None:
            namespace = await business.namespace_for(db, user, departments, dataset_id)

    def projection(entity, filtered=True):
        query, table, view, _ = business.query_for(
            domain,
            entity,
            departments,
            namespace,
            dataset_id=dataset_id,
            staff_output=True,
        )
        keys = business.supported_filters(query, domain, entity)
        if filtered:
            query = business.apply_business_filters(
                query, domain, entity, departments, filters, subset=False
            )
            if entity == "applicants":
                query = business.filter_applicants(query, departments, namespace, filters)
        return query, table, view, keys

    def target(entity, keys, **params):
        values = {key: getattr(filters, key) for key in keys if getattr(filters, key)}
        if (
            dataset_id is not None
            and domain == "admissions"
            and entity in {"applications", "applicants"}
        ):
            values["dataset_id"] = dataset_id
        return {"entity": entity, "params": {**values, **params}}

    entities = {metric.entity for metric in METRICS[domain]}
    predicates = business.SUBSETS
    totals = {}
    updated = {}
    keys_by_entity = {}
    admissions_analytics = None
    granularity = getattr(filters, "granularity", "month")
    for entity in sorted(entities):
        query, table, _, keys = projection(entity)
        keys_by_entity[entity] = keys
        if domain == "admissions" and namespace is None:
            totals[entity] = {"total": 0}
            continue
        checks = predicates.get(entity, {})
        update = business.last_sync(table, departments, domain)
        if domain == "admissions" and entity == "applications":
            admissions_analytics, aggregate_total = await admissions.aggregate(
                db,
                query.add_columns(m.Admission.applicant_id, update.label("last_sync")),
                granularity,
            )
            # These KPI numerators come from the same SQL statement as their breakdowns.
            totals[entity] = {
                "total": aggregate_total["application_count"],
                **{
                    subset: aggregate_total[field]
                    for field, subset in admissions.ALL_COUNTS.items()
                },
            }
            updated[entity] = aggregate_total["last_sync"]
            continue
        columns = [
            literal(1).label("record"),
            *(condition().label(f"subset_{key}") for key, condition in checks.items()),
        ]
        if update is not None:
            columns.append(update.label("last_sync"))
        rows = query.with_only_columns(*columns, maintain_column_froms=True).subquery()
        aggregates = [
            func.count().label("total"),
            *(func.count().filter(rows.c[f"subset_{key}"]).label(key) for key in checks),
        ]
        if update is not None:
            aggregates.append(func.max(rows.c.last_sync).label("last_sync"))
        totals[entity] = dict(
            (await db.execute(select(*aggregates).select_from(rows))).mappings().one()
        )
        updated[entity] = totals[entity].get("last_sync")

    def count(entity, subset=None):
        return totals[entity].get(subset or "total", 0)

    def metric_state(entity, subset):
        if domain == "admissions" and namespace is None:
            return "NO_SOURCE"
        if subset in {"missing-grade", "recorded-grade"} and not (
            count(entity, "missing-grade") + count(entity, "recorded-grade")
        ):
            return "NOT_APPLICABLE"
        return "AVAILABLE"

    def metric_item(metric):
        entity = metric.entity
        _, table, _, keys = projection(entity, filtered=False)
        state = metric_state(entity, metric.subset)
        # A zero for a subgroup is meaningful when the parent population exists.
        if state == "AVAILABLE" and not count(entity) and not base_totals.get(entity):
            state = "NO_DATA"
        return {
            "key": metric.key,
            "label": metric.label,
            "unit": metric.unit,
            **(
                {"unit_kind": "applicant" if entity == "applicants" else "application"}
                if domain == "admissions"
                else {}
            ),
            "value": count(entity, metric.subset) if state == "AVAILABLE" else None,
            "state": state,
            "definition": metric.definition,
            "source": f"app.{table.name}",
            "business_key": [col.name for col in table.primary_key],
            "supported_filters": keys,
            "updated_at": updated.get(entity),
            "drilldown": target(
                entity, keys, **({"subset": metric.subset} if metric.subset else {})
            ),
        }

    base_totals = {}
    if namespace is not None or domain != "admissions":
        base_queries = [
            projection(entity, filtered=False)[0]
            .with_only_columns(literal(1), maintain_column_froms=True)
            .limit(1)
            .exists()
            .label(entity)
            for entity in entities
            if not count(entity) and any(getattr(filters, key) for key in keys_by_entity[entity])
        ]
        if base_queries:
            base_totals = (await db.execute(select(*base_queries))).mappings().one()

    options = []
    charts = []
    if domain != "admissions" or namespace is not None:
        option_queries = []
        for key, (_, entity, name) in FILTER_OPTIONS[domain].items():
            query, _, _, _ = projection(entity, filtered=False)
            value, caption = query.selected_columns[key], query.selected_columns[name]
            option_queries.append(
                query.with_only_columns(
                    literal(key).label("key"),
                    value.label("value"),
                    caption.label("label"),
                    maintain_column_froms=True,
                )
                .where(value.is_not(None), value != "")
                .distinct()
            )
        option_rows = (await db.execute(union_all(*option_queries))).mappings().all()
        for key, (label, _, _) in FILTER_OPTIONS[domain].items():
            values = [
                {"value": row["value"], "label": row["label"]}
                for row in option_rows
                if row["key"] == key
            ]
            if values:
                options.append(
                    {
                        "key": key,
                        "label": label,
                        "options": sorted(values, key=lambda row: row["label"] or row["value"]),
                    }
                )
        for title, entity, key, label, unit in GROUPS[domain]:
            query, _, _, keys = projection(entity)
            drill_entity = entity
            value, caption = query.selected_columns[key], query.selected_columns[label]
            measure = func.count()
            if domain == "hr" and entity == "assignments":
                drill_entity = "employees"
                query = query.where(business.current_assignment())
                measure = func.count(func.distinct(m.Assignment.employee_id))
            points = (
                await db.execute(
                    query.with_only_columns(
                        value.label("key"),
                        caption.label("label"),
                        measure.label("value"),
                        maintain_column_froms=True,
                    )
                    .where(value.is_not(None), value != "")
                    .group_by(value, caption)
                    .order_by(measure.desc(), caption, value)
                )
            ).mappings()
            charts.append(
                {
                    "label": title,
                    "unit": unit,
                    "points": [
                        {
                            "label": row["label"],
                            "value": row["value"],
                            "drilldown": target(drill_entity, keys, **{key: row["key"]}),
                        }
                        for row in points
                    ],
                }
            )
    if domain == "admissions":
        admissions_analytics = admissions_analytics or admissions.empty_analytics(granularity)
        state = metric_state("applications", None)
        if (
            state == "AVAILABLE"
            and not count("applications")
            and not base_totals.get("applications")
        ):
            state = "NO_DATA"
        admissions_analytics["state"] = state
        keys = keys_by_entity["applications"]
        if namespace is not None:
            for dimension, label in (
                ("major", "Hồ sơ theo ngành"),
                ("method", "Hồ sơ theo phương thức"),
            ):
                charts.append(
                    {
                        "label": label,
                        "unit": "hồ sơ",
                        "points": [
                            {
                                "label": row[f"{dimension}_name"],
                                "value": row["application_count"],
                                "drilldown": target(
                                    "applications",
                                    keys,
                                    **(
                                        {"subset": "unknown-method"}
                                        if dimension == "method" and row["method_code"] is None
                                        else {f"{dimension}_code": row[f"{dimension}_code"]}
                                    ),
                                ),
                            }
                            for row in admissions_analytics[f"by_{dimension}"]
                        ],
                    }
                )
            charts.append(
                {
                    "label": "Xu hướng đăng ký theo thời gian",
                    "unit": "hồ sơ",
                    "points": [
                        {
                            "label": row["period_start"].isoformat(),
                            "value": row["application_count"],
                            "drilldown": target(
                                "applications",
                                keys,
                                application_from=row["period_start"].isoformat(),
                                application_through=row["period_end"].isoformat(),
                            ),
                        }
                        for row in admissions_analytics["registration_trend"]["points"]
                    ],
                }
            )
    for title, entity, unit, groups in SUBSET_GROUPS.get(domain, ()):
        charts.append(
            {
                "label": title,
                "unit": unit,
                "points": [
                    {
                        "label": label,
                        "value": count(entity, subset),
                        "drilldown": target(entity, keys_by_entity[entity], subset=subset),
                    }
                    for subset, label in groups
                    if count(entity, subset)
                ],
            }
        )
    return {
        "domain": domain,
        "dataset_id": dataset_id,
        "sources": sources,
        "filters": options,
        "metrics": [metric_item(metric) for metric in METRICS[domain]],
        "charts": charts,
        **({"admissions_analytics": admissions_analytics} if domain == "admissions" else {}),
        "checks": [
            {
                "label": label,
                "action": action,
                "value": count(entity, subset),
                "unit": unit,
                "drilldown": target(entity, keys_by_entity[entity], subset=subset),
            }
            for label, entity, subset, action, unit in TASKS.get(domain, ())
            if count(entity, subset)
        ],
    }
