"""Aggregate field coverage for open jobs. Never output field values."""
from collections import Counter, defaultdict
from http.client import HTTPException
import json
import re

from .config import ROOT, settings
from .jobs import inventory, page


def norm(name):
    return " ".join(re.findall(r"[^_\W]+", name.casefold())) if isinstance(name, str) else ""


def filled(value):
    if isinstance(value, str):
        return value.strip().casefold() not in ("", "null", "undefined")
    if isinstance(value, (list, dict)):
        return any(filled(v) for v in (value.values() if isinstance(value, dict) else value))
    return value is not None


def aliases(rows):
    result = defaultdict(set)
    for row in rows:
        target = row.get("target_proposal") or ""
        if "Job custom attribute: " not in target:
            continue
        label = norm(target.split("Job custom attribute: ")[1].split(" (custom_field_")[0])
        field = row["field"]
        description = row.get("description") or ""
        if field.startswith("job_cf_"):
            result[label].add(norm(field[7:]))
        elif description.startswith("job custom field: "):
            result[label].add(norm(description.split(": ", 1)[1].split()[0]))
        elif field == "job_category_name":
            result[label].add("@category")
    return result


class Coverage:
    def __init__(self, rules=None, mapping=()):
        self.rules = rules
        self.aliases = aliases(mapping)
        self.groups = Counter()
        self.catalog = defaultdict(Counter)
        self.required = defaultdict(Counter)
        self.invalid = 0

    def add(self, job):
        dept = norm(job.get("department"))
        group = dept or "(sin departamento)"
        self.groups[group] += 1
        data = job.get("customField")
        if not isinstance(data, list):
            self.invalid += 1
            data = []
        values = defaultdict(list)
        present = {}
        for item in data:
            if not isinstance(item, dict):
                self.invalid += 1
                continue
            code, key = item.get("fieldCode"), item.get("key")
            names = {norm(code), norm(key)} - {""}
            if not names:
                self.invalid += 1
                continue
            label = str(code or key)
            value = item.get("value")
            present[label] = present.get(label, False) or filled(value)
            if filled(value):
                for name in names:
                    values[name].append(value)
        for label, valid in present.items():
            self.catalog[label]["present"] += 1
            self.catalog[label]["filled"] += int(valid)
        if not self.rules or not dept:
            return
        if filled(job.get("category")):
            values["@category"].append(job["category"])
        match = dept == norm(self.rules["department"])
        scope = "when_match" if match else "otherwise"
        for field in self.rules["required"] + self.rules[scope]:
            name = norm(field)
            found = [v for k in self.aliases[name] | {name} for v in values.get(k, [])]
            constant = self.rules["constants"].get(field) if match else None
            if constant is not None:
                status = "conflict" if any(v != constant for v in found) else "constant"
            else:
                status = "found" if found else "unresolved"
            self.required[(scope, field)][status] += 1

    def show(self, total):
        print("Departamentos:", json.dumps(self.groups, ensure_ascii=False))
        print("Código | con valor | vacío | ausente")
        for code, counts in sorted(self.catalog.items()):
            print(json.dumps(code, ensure_ascii=False), counts["filled"],
                  counts["present"] - counts["filled"], total - counts["present"], sep=" | ")
        print("Estructuras no reconocidas:", self.invalid)
        if self.rules:
            print("Coincidencias preliminares. Grupo principal:", self.rules["department"])
            for (scope, field), counts in sorted(self.required.items()):
                print(scope, field, dict(counts))
        else:
            print("Sin private/rules.local.json. Solo se evaluó el catálogo de origen.")


def main():
    cfg = settings("JOBVITE_BASE_URL", "JOBVITE_API_KEY", "JOBVITE_API_SECRET")
    folder = ROOT / "private"
    rules = folder / "rules.local.json"
    mapping = folder / "mapping.json"
    coverage = Coverage(json.loads(rules.read_text(encoding="utf-8-sig")) if rules.exists() else None,
                        json.loads(mapping.read_text(encoding="utf-8-sig")) if mapping.exists() else [])
    if not mapping.exists():
        print("Sin private/mapping.json. No se aplicaron equivalencias de campos.")
    stats, _, _ = inventory(lambda start: page(cfg, start), on_job=coverage.add)
    if stats["received"] != stats["open"]:
        print("Revisar duplicados, estados o IDs ausentes. Se cuentan solo Open únicas.")
    coverage.show(stats["open"])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error))
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"{type(error).__name__}: revisa la conexión y los archivos de configuración.")
