# Terraform

Infrastructure code will be added incrementally for Cloud Run, Cloud SQL, Cloud
Storage, Artifact Registry, IAM, Secret Manager, monitoring, and backups.

- `environments/dev`: low-cost development composition
- `environments/prod`: protected production composition
- `modules`: reusable resource modules with least-privilege IAM

Terraform state must use a protected remote backend and must never be committed.
