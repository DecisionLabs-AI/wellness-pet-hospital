"""Canonical DAG/task definitions shared by the API and the runner."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DagDefinition:
    dag_id: str
    description: str
    tags: tuple[str, ...]
    tasks: tuple[str, ...]
    dependencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    owner: str = "dp-core"


RAW_ENTITIES = (
    "appointments",
    "branches",
    "breeds",
    "customers",
    "doctor_schedules",
    "employees",
    "invoice_items",
    "invoices",
    "payments",
    "pet_allergies",
    "pets",
    "prescription_items",
    "prescriptions",
    "products",
    "species",
    "vaccinations",
    "visit_queues",
    "visits",
)

MART_TASKS = (
    "dim_date",
    "dim_branch",
    "dim_customer",
    "dim_pet",
    "dim_employee",
    "dim_product",
    "fct_visits",
    "fct_invoice_lines",
    "fct_payments",
)

CRM_TASKS = (
    "check_dwh_snapshot", "build_pet_features", "calculate_historical_value",
    "score_nonreturn_risk", "assign_crm_priority", "build_dashboard_profile", "verify_and_publish",
)

FULL_PIPELINE_ID = "wph_full_pipeline"
LEGACY_CRM_ID = "wph_dwh_to_crm"
SCORE_ID = "wph_pet_model_score"
OPS_ID = "wph_crm_daily_ops"
OPS_TASK = "refresh_actionable_queue"
FULL_PIPELINE_STEPS = ("wph_raw_to_stg", "wph_stg_to_postgres", OPS_ID)

DAGS = {
    FULL_PIPELINE_ID: DagDefinition(
        FULL_PIPELINE_ID,
        "Run RAW → STG → PostgreSQL → CRM Daily Ops. Monthly scoring is triggered separately.",
        ("dp-core", "end-to-end", "manual"),
        FULL_PIPELINE_STEPS,
        dict(zip(FULL_PIPELINE_STEPS[1:], ((step,) for step in FULL_PIPELINE_STEPS[:-1]))),
    ),
    "wph_raw_to_stg": DagDefinition(
        "wph_raw_to_stg",
        "Validate each complete RAW file before loading it into STG; log errors and retry corrected files.",
        ("dp-core", "RAW → STG", "idempotent", "manual"),
        RAW_ENTITIES,
    ),
    "wph_stg_to_sqlite": DagDefinition(
        "wph_stg_to_sqlite",
        "Validate Drive STG, consolidate history by business key, upsert into local warehouse.db, then verify rows and financial totals. Failed table transactions roll back.",
        ("dp-core", "STG → DWH", "SQLite", "6 dimensions", "3 facts"),
        MART_TASKS,
        {
            "fct_visits": ("dim_date", "dim_branch", "dim_customer", "dim_pet", "dim_employee"),
            "fct_invoice_lines": (
                "dim_date",
                "dim_branch",
                "dim_customer",
                "dim_pet",
                "dim_product",
            ),
            "fct_payments": ("dim_date", "dim_branch", "dim_customer"),
        },
    ),
    "wph_dwh_to_crm": DagDefinition(
        "wph_dwh_to_crm",
        "Read a verified warehouse snapshot, build point-in-time features, score the frozen model, and publish a verified CRM Dashboard profile.",
        ("data-science", "historical", "frozen model"),
        CRM_TASKS,
        {task: (CRM_TASKS[index - 1],) for index, task in enumerate(CRM_TASKS) if index},
        owner="ds-core",
    ),
    SCORE_ID: DagDefinition(
        SCORE_ID, "Score Sukhumvit pets with the frozen Random Forest and publish a verified snapshot.",
        ("ds-core", "monthly scoring", "manual"), CRM_TASKS,
        {task: (CRM_TASKS[index - 1],) for index, task in enumerate(CRM_TASKS) if index}, owner="ds-core",
    ),
    OPS_ID: DagDefinition(
        OPS_ID, "Refresh Sukhumvit CRM follow-up eligibility without changing published scores.",
        ("dp-core", "daily CRM", "manual"), (OPS_TASK,),
    ),
    "wph_stg_to_postgres": DagDefinition(
        "wph_stg_to_postgres",
        "Read only the selected STG date, upsert Dimensions and Facts without deleting other dates, and verify the atomic PostgreSQL batch. SQLite stays unchanged.",
        ("dp-core", "STG → DWH", "PostgreSQL", "parallel", "manual"),
        MART_TASKS,
        {
            "fct_visits": ("dim_date", "dim_branch", "dim_customer", "dim_pet", "dim_employee"),
            "fct_invoice_lines": ("dim_date", "dim_branch", "dim_customer", "dim_pet", "dim_product", "fct_visits"),
            "fct_payments": ("dim_date", "dim_branch", "dim_customer"),
        },
    ),
}


CODE_FILES = {
    FULL_PIPELINE_ID: "app/pipeline/runner.py",
    SCORE_ID: "app/pipeline/tasks/dwh_to_crm.py",
    OPS_ID: "app/pipeline/tasks/crm_daily_ops.py",
    "wph_stg_to_postgres": "app/pipeline/postgres_dwh.py",
    "wph_dwh_to_crm": "app/pipeline/tasks/dwh_to_crm.py",
    "wph_raw_to_stg": "app/pipeline/tasks/raw_to_stg.py",
    "wph_stg_to_sqlite": "app/pipeline/tasks/stg_to_dwh.py",
}
