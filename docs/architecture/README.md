# Target architecture

```mermaid
flowchart LR
  staff["Hospital users"] --> web["Cloud Run Service\nNext.js Web + API"]
  files["CSV / Excel"] --> landing["Cloud Storage\nlanding"]
  landing --> loader["Cloud Run Job\ndata-loader"]
  loader --> db["Cloud SQL\nPostgreSQL"]
  web --> db
  web --> docs["Cloud Storage\ndocuments and pet images"]
  db -. future CDC .-> bq["BigQuery"]
  bq -.-> dashboard["Looker Studio"]
```

Cloud Run provides compute, not durable data storage. Operational rows are stored
in Cloud SQL; source files and binary objects are stored in Cloud Storage.
