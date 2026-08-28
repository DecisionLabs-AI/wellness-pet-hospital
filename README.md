# Wellness Pet Hospital

Logical data model and presentation materials for the Wellness Pet Hospital MVP.

## Data model

- PostgreSQL relational OLTP model
- 17 tables and 29 relationships
- Visit-centered workflow supporting walk-in and appointment services
- Separate doctor schedules, queues, triage, prescriptions, vaccinations, invoices, and payments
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

## Repository contents

- `index.html` — interactive HTML presentation
- `database/Wellness_Pet_Hospital.dbml` — schema for dbdiagram.io
- `docs/Wellness_Pet_Hospital_Data_Dictionary.xlsx` — Excel data dictionary
- `docs/Wellness_Pet_Hospital_Slides.html` — standalone presentation copy

## View the presentation

Open `index.html` directly or serve the repository with any static HTTP server.

Production presentation:

https://wellness-pet-hospital-slides-kanpiromnida-7976s-projects.vercel.app

