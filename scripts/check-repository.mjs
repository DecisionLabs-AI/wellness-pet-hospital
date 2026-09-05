import { access, readFile } from "node:fs/promises";

const required = [
  "apps/web/package.json",
  "jobs/data-loader/package.json",
  "packages/database/package.json",
  "database/Wellness_Pet_Hospital.dbml",
  "docs/data-dictionary.xlsx",
  "docs/presentation/index.html",
  "infra/terraform/README.md",
];

for (const path of required) {
  await access(path);
}

for (const path of [
  "package.json",
  "apps/web/package.json",
  "jobs/data-loader/package.json",
  "packages/database/package.json",
  "packages/validation/package.json",
  "packages/shared/package.json",
]) {
  JSON.parse(await readFile(path, "utf8"));
}

const dbml = await readFile("database/Wellness_Pet_Hospital.dbml", "utf8");
const tableCount = [...dbml.matchAll(/^Table\s+/gm)].length;
const refCount = [...dbml.matchAll(/^Ref:/gm)].length;

if (tableCount !== 18 || refCount !== 31) {
  throw new Error(`Unexpected DBML shape: ${tableCount} tables, ${refCount} refs`);
}

console.log(`Repository check passed: ${tableCount} tables, ${refCount} relationships.`);
