"""`modifies` edge rules from the application pack's `change-targets.yml` (core 0.3.0; OI-59, OI-143) [P].

The file says, as data, which Service a change touches: a file path prefix inside a Git repository, or a Jira component
inside a project, names the link-index key of the Service. Each rule in the file becomes one `EdgeRule`:

    Change (the carrier record itself) -[modifies]-> the entity bound to the row's target key

Nothing is guessed. A changed file under no mapped path, or a component with no row, makes no edge; a target key that
resolves to no entity or to several makes no edge and is counted as unresolved (`EdgeProjector`). Placeholder rows are
skipped. A file that breaks the format fails with ConfigError, so a wrong table never loads quietly.

Not wired yet: `ingest/run.py` builds the projector from `edges.rules` in config only, and the pack loader
(`usep.ontology.bundle`) does not read this file. The caller passes the rules to `EdgeProjector` next to the config rules.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from usep.core.errors import ConfigError
from usep.edges.domain import CARRIER, MATCH_EXACT, MATCH_PREFIX, EdgeEnd, EdgeRule, TargetRow

FILE_NAME = "change-targets.yml"
EDGE_TYPE = "modifies"
_RULE_KEYS = {"id", "source_system", "carrier_kind", "when", "scope_field", "value_field", "match", "rows", "note"}
_ROW_KEYS = {"scope", "value", "target", "status", "note"}


def _placeholder(row: Mapping[str, Any]) -> bool:
    texts = [row.get("scope"), row.get("value"), (row.get("target") or {}).get("value") if isinstance(row.get("target"), Mapping) else None]
    return row.get("status") == "placeholder" or any(isinstance(t, str) and t.strip().startswith("<") for t in texts)


def rules_from_change_targets(data: Any, where: str = FILE_NAME) -> list[EdgeRule]:
    """Edge rules for the parsed content of a `change-targets.yml`. Rules come back sorted by id."""
    if data is None:
        return []
    if not isinstance(data, Mapping) or set(data) - {"change_targets"}:
        raise ConfigError(f"{where}: holds only change_targets")
    specs = data.get("change_targets") or []
    if not isinstance(specs, list):
        raise ConfigError(f"{where}: change_targets must be a list")
    rules: dict[str, EdgeRule] = {}
    for spec in specs:
        if not isinstance(spec, Mapping) or set(spec) - _RULE_KEYS:
            raise ConfigError(f"{where}: a rule has keys {sorted(_RULE_KEYS)}")
        rule_id = spec.get("id")
        at = f"{where} ({rule_id})"
        for key in ("id", "carrier_kind", "scope_field", "value_field"):
            if not isinstance(spec.get(key), str) or not spec[key].strip():
                raise ConfigError(f"{at}: {key} is required")
        if rule_id in rules:
            raise ConfigError(f"{at}: rule id used twice")
        match = spec.get("match", MATCH_EXACT)
        if match not in (MATCH_EXACT, MATCH_PREFIX):
            raise ConfigError(f"{at}: match must be exact or prefix")
        when = spec.get("when") or {}
        if not isinstance(when, Mapping) or not all(isinstance(v, list) and v for v in when.values()):
            raise ConfigError(f"{at}: when is a map from a field to a non-empty list of values")
        rows: list[TargetRow] = []
        seen: dict[tuple[str, str], tuple[str, str]] = {}
        for row in spec.get("rows") or []:
            if not isinstance(row, Mapping) or set(row) - _ROW_KEYS:
                raise ConfigError(f"{at}: a row has keys {sorted(_ROW_KEYS)}")
            if _placeholder(row):
                continue
            target = row.get("target")
            parts = [row.get("scope"), row.get("value")]
            parts += [target.get("key_type"), target.get("value")] if isinstance(target, Mapping) and set(target) <= {"key_type", "value"} else [None]
            if not all(isinstance(p, str) and p.strip() for p in parts):
                raise ConfigError(f"{at}: a row needs scope, value and target {{key_type, value}}")
            scope, value, key_type, key_value = (p.strip() for p in parts)
            if match == MATCH_PREFIX:
                value = str(row["value"])                       # a path prefix is used as written
                ident = (scope.casefold(), value)
            else:
                ident = (scope.casefold(), value.casefold())
            if seen.setdefault(ident, (key_type, key_value)) != (key_type, key_value):
                raise ConfigError(f"{at}: {scope} / {value} is mapped to two targets")
            rows.append(TargetRow(scope, value, key_type, key_value))
        rules[rule_id] = EdgeRule(
            name=rule_id, carrier_kind=spec["carrier_kind"], edge_type=EDGE_TYPE,
            from_end=EdgeEnd(CARRIER, ""),
            to_end=EdgeEnd("", spec["value_field"], table=tuple(rows), scope_path=spec["scope_field"], match=match),
            when=tuple(sorted((str(k), tuple(sorted(str(v).strip().casefold() for v in vals))) for k, vals in when.items())),
        )
    return [rules[k] for k in sorted(rules)]


def load_change_target_rules(pack_dir: str | Path) -> list[EdgeRule]:
    """Rules from `<pack_dir>/change-targets.yml`; an application pack without the file has none."""
    path = Path(pack_dir) / FILE_NAME
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as fh:
        return rules_from_change_targets(yaml.safe_load(fh), where=f"{Path(pack_dir).name}/{FILE_NAME}")
