# Wellness Pet Hospital

Monorepo foundation for the Wellness Pet Hospital MVP. The repository keeps the
operational application, data ingestion job, shared database contract,
infrastructure definitions, and delivery documents versioned together.

## Data model

- PostgreSQL relational OLTP model
- 18 tables and 31 relationships
- Visit-centered workflow supporting walk-in and appointment services
- Role-based employees with separate doctor schedules, queues, triage, prescriptions, vaccinations, invoices, and payments
- Normalized species and breeds, with multiple allergy records stored per pet
- Product master combines medicines, vaccines, medical supplies, and pet products using `product_type`
- Scalar fields only; no semi-structured JSON data

## Architecture

The recommended Google Cloud architecture follows:

`Input → Data Source → Processing → Storage → Consumer`

- Processing: Cloud Run and Cloud Scheduler
- Storage: Cloud SQL for PostgreSQL and Cloud Storage
- Security: Identity/RBAC, Secret Manager, and PostgreSQL RLS
- Consumer: LINE/Email, Looker Studio, and Cloud Monitoring
- Platform: Cloud Build, Artifact Registry, Backup, and PITR

## Repository layout

| Path | Responsibility | Deployment target |
| --- | --- | --- |
| `apps/web` | Future Next.js hospital application and API | Cloud Run Service |
| `jobs/data-loader` | File validation and batch ingestion | Cloud Run Job |
| `packages/database` | Executable schema, migrations, and seeds | Cloud SQL for PostgreSQL |
| `packages/validation` | Shared validation contracts | Used by web and loader |
| `packages/shared` | Shared types and utilities | Used by all TypeScript packages |
| `infra/terraform` | Development and production GCP infrastructure | Google Cloud |
| `database` | DBML and data-model documentation | dbdiagram.io |
| `data` | Import templates and anonymized samples only | Not deployed |
| `docs` | Architecture, presentation, and data dictionary | Vercel/static hosting |

The directories are intentionally scaffolds. Application and infrastructure
implementation will be added only when the relevant delivery phase begins.

## Data ingestion boundary

`Cloud Storage landing → Cloud Run Job → validation/staging → Cloud SQL`

Never commit real customer, pet, clinical, payment, or exported production data.
Only anonymized examples are allowed under `data/samples`.

## View the presentation

Open `index.html` directly or serve the repository with any static HTTP server.
The canonical presentation copy is also stored at `docs/presentation/index.html`.

Production presentation:

https://wellness-pet-hospital-slides.vercel.app
