# Web application

Reserved for the future Next.js operational application and API.

- Runtime target: Cloud Run Service
- Listen on the `PORT` environment variable
- Health endpoint: `/api/health`
- Database access: `@wellness/database`
- Shared validation: `@wellness/validation`
- Secrets: Google Secret Manager; never committed environment files

The application should remain stateless. Uploaded files go to Cloud Storage and
transactional records go to Cloud SQL for PostgreSQL.
