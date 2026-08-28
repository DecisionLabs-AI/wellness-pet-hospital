# Database package

This package will contain the executable PostgreSQL schema, migration history,
seed data, and connection factory shared by the application and loader.

Rules:

- Production structure changes only through reviewed migrations.
- Keep schema definitions aligned with `database/Wellness_Pet_Hospital.dbml`.
- Update the DBML, ER diagram, and Excel data dictionary in the same change.
- Do not put source-system mappings or UI-specific queries in this package.
