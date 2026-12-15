"""Idempotent attribution of historical daily token rows to model companies."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

from .config import _atomic_write_json
from .executor import extract_token_company, extract_tokens_used
from .store import (
    COMPANIES_VERSION, KNOWN_COMPANY_IDS, TriBodyStore, _read_json, _read_jsonl,
    classify_company, empty_companies, is_migrated_companies,
)

_RUN_RE = re.compile(r"\bRUN-[A-Za-z0-9]+\b")


def _append_unique(values: list[str], value: str) -> None:
    if value and value not in values:
        values.append(value)


def _parse_at_dates(value: Any) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, None
    text = value.strip()
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
        if not match:
            return None, None
        date_text = match.group(1)
        return date_text, date_text
    if parsed.tzinfo is None:
        date_text = parsed.date().isoformat()
        return date_text, date_text
    return (
        parsed.astimezone().date().isoformat(),
        parsed.astimezone(dt.timezone.utc).date().isoformat(),
    )


def _file_date(path: Path) -> str | None:
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
    except OSError:
        return None


def _row_total(row: dict[str, Any]) -> int:
    total = row.get("total")
    if type(total) is int and total >= 0:
        return total
    values = []
    for role in ("hub", "executor", "advisor"):
        value = row.get(role, 0)
        values.append(value if type(value) is int and value > 0 else 0)
    return sum(values)


def _new_entry() -> dict[str, Any]:
    return {
        "providers": [],
        "models": [],
        "companies": [],
        "modes": [],
        "tokens": set(),
        "task_ids": [],
        "local_dates": [],
        "utc_dates": [],
    }


def _merge_row_markers(entry: dict[str, Any], row: dict[str, Any], *, include_tokens: bool = False) -> None:
    for field, key in (("provider", "providers"), ("model", "models"), ("company", "companies")):
        value = row.get(field)
        if isinstance(value, str) and value.strip():
            _append_unique(entry[key], value.strip())
    for field in ("mode", "executor_mode"):
        value = row.get(field)
        if isinstance(value, str) and value.strip():
            _append_unique(entry["modes"], value.strip())
    if include_tokens:
        value = row.get("tokens")
        if type(value) is int and value > 0:
            entry["tokens"].add(value)
    task_id = row.get("task_id")
    if isinstance(task_id, str) and task_id.strip():
        _append_unique(entry["task_ids"], task_id.strip())
    local_date, utc_date = _parse_at_dates(row.get("at"))
    if local_date:
        _append_unique(entry["local_dates"], local_date)
    if utc_date:
        _append_unique(entry["utc_dates"], utc_date)


def _combine_markers(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key in ("providers", "models", "companies", "modes", "task_ids"):
        for value in source.get(key, []):
            _append_unique(target[key], value)


def _entry_status(entry: dict[str, Any] | None) -> tuple[str, str | None]:
    """Return (known|conflict|none, company) from stored structured markers."""
    if not entry:
        return "none", None
    found: set[str] = set()
    for provider in entry.get("providers", []):
        mapped = classify_company(provider=provider)
        if mapped != "unknown":
            found.add(mapped)
    for model in entry.get("models", []):
        mapped = classify_company(model=model)
        if mapped != "unknown":
            found.add(mapped)
    for company in entry.get("companies", []):
        mapped = classify_company(company=company)
        if mapped != "unknown":
            found.add(mapped)
    for mode in entry.get("modes", []):
        mapped = classify_company(provider=mode)
        if mapped != "unknown":
            found.add(mapped)
    if len(found) > 1:
        return "conflict", None
    if len(found) == 1:
        return "known", next(iter(found))
    return "none", None


def _scheduler_index(store: TriBodyStore) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in _read_jsonl(store.scheduler_path):
        if not isinstance(row, dict):
            continue
        run_id = row.get("run_id")
        if not isinstance(run_id, str) or not run_id.startswith("RUN-"):
            continue
        entry = index.setdefault(run_id, _new_entry())
        _merge_row_markers(entry, row, include_tokens=row.get("phase") in (None, "after"))
    return index


def _task_index(store: TriBodyStore) -> dict[str, dict[str, Any]]:
    raw = _read_json(store.tasks_path, [])
    index: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, list):
        return index
    for row in raw:
        if not isinstance(row, dict):
            continue
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            continue
        entry = _new_entry()
        _merge_row_markers(entry, row)
        index[task_id] = entry
    return index


def _dispatch_index(store: TriBodyStore) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in _read_jsonl(store.dispatches_path):
        if not isinstance(row, dict):
            continue
        run_ids: list[str] = []
        direct = row.get("run_id")
        if isinstance(direct, str) and direct.startswith("RUN-"):
            _append_unique(run_ids, direct)
        summary = row.get("summary")
        if isinstance(summary, str):
            for found in _RUN_RE.findall(summary):
                _append_unique(run_ids, found)
        if not run_ids:
            continue
        for run_id in run_ids:
            entry = index.setdefault(run_id, _new_entry())
            _merge_row_markers(entry, row)
    return index


def _run_tokens(
    run_entry: dict[str, Any] | None,
    log_tokens: int | None,
) -> tuple[int | None, bool]:
    """Return (tokens, trusted).

    Tokens from a consistent scheduler entry are authoritative; tokens parsed
    from legacy run logs are a fallback and therefore untrusted.
    """
    if run_entry:
        values = run_entry["tokens"]
        if len(values) > 1:
            return None, False
        if len(values) == 1:
            value = next(iter(values))
            return (value, True) if value > 0 else (None, False)
    if log_tokens is not None and log_tokens > 0:
        return log_tokens, False
    return None, False


def _collect_evidence(
    store: TriBodyStore,
    raw: dict[str, Any],
    ledger_dates: set[str],
) -> dict[str, dict[str, Any]]:
    recorded = raw.get("recorded_keys")
    recorded = [str(key).strip() for key in recorded if isinstance(key, str)] if isinstance(recorded, list) else []
    run_ids = [key for key in recorded if key.startswith("RUN-")]
    scheduler = _scheduler_index(store)
    dispatches = _dispatch_index(store)
    if not recorded:
        discovered: set[str] = set(scheduler) | set(dispatches)
        try:
            discovered |= {path.stem for path in (store.data_dir / "runs").glob("RUN-*.log")}
        except OSError:
            pass
        run_ids = sorted(discovered)
    if not run_ids:
        return {}
    tasks = _task_index(store)
    runs_dir = store.data_dir / "runs"
    evidence: dict[str, dict[str, Any]] = {}
    for run_id in run_ids:
        sched = scheduler.get(run_id)
        sched_status, sched_company = _entry_status(sched)
        sched_token_values = sched["tokens"] if sched else set()
        sched_unique_tokens = len(sched_token_values) == 1
        log_path = runs_dir / f"{run_id}.log"
        log_exists = log_path.is_file()
        log_date = _file_date(log_path) if log_exists else None
        need_log_text = not (sched_unique_tokens and sched_status == "known")
        log_tokens = None
        log_company = None
        if need_log_text and log_exists:
            try:
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                log_text = None
            if log_text:
                log_tokens = extract_tokens_used(log_text)
                log_company = extract_token_company(log_text)
        tokens, trusted = _run_tokens(sched, log_tokens)
        if tokens is None:
            continue
        lower = _new_entry()
        disp = dispatches.get(run_id)
        task_ids: list[str] = []
        for source in (sched, disp):
            if source:
                for task_id in source["task_ids"]:
                    _append_unique(task_ids, task_id)
        if disp:
            _combine_markers(lower, disp)
        for task_id in task_ids:
            task_entry = tasks.get(task_id)
            if task_entry:
                _combine_markers(lower, task_entry)
        if sched_status == "conflict":
            company = "unknown"
        elif sched_status == "known":
            company = sched_company
            if log_company not in (None, "unknown") and log_company != company:
                company = "unknown"
        elif log_company and log_company != "unknown":
            company = log_company
        else:
            lower_status, lower_company = _entry_status(lower)
            company = lower_company if lower_status == "known" else "unknown"
        if company not in KNOWN_COMPANY_IDS:
            continue
        date_candidates: list[str] = []
        if sched:
            for date_text in [*sched["local_dates"], *sched["utc_dates"]]:
                _append_unique(date_candidates, date_text)
        if log_date:
            _append_unique(date_candidates, log_date)
        if disp:
            for date_text in [*disp["local_dates"], *disp["utc_dates"]]:
                _append_unique(date_candidates, date_text)
        date_text = next((candidate for candidate in date_candidates if candidate in ledger_dates), None)
        if date_text is None:
            continue
        evidence[run_id] = {
            "date": date_text,
            "tokens": tokens,
            "company": company,
            "trusted": trusted,
        }
    return evidence


def _attribute_day(row: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, int]:
    total = _row_total(row)
    executor = row.get("executor", 0)
    executor_tokens = executor if type(executor) is int and executor > 0 else 0
    budget = min(executor_tokens, total)
    companies = empty_companies()
    trusted = [item for item in runs if item.get("trusted")]
    untrusted = [item for item in runs if not item.get("trusted")]
    attributed = 0

    if trusted:
        trusted_total = sum(item["tokens"] for item in trusted)
        if trusted_total <= budget:
            for item in trusted:
                companies[item["company"]] += item["tokens"]
            attributed = trusted_total
            untrusted_total = sum(item["tokens"] for item in untrusted)
            if untrusted_total and attributed + untrusted_total <= budget:
                for item in untrusted:
                    companies[item["company"]] += item["tokens"]
                attributed += untrusted_total
        else:
            remaining = budget
            for item in trusted:
                if remaining <= 0:
                    break
                amount = min(item["tokens"], remaining)
                companies[item["company"]] += amount
                remaining -= amount
                attributed += amount
    else:
        untrusted_total = sum(item["tokens"] for item in untrusted)
        if untrusted_total <= budget:
            for item in untrusted:
                companies[item["company"]] += item["tokens"]
            attributed = untrusted_total

    companies["unknown"] = total - attributed
    return companies


def migrate_token_companies(store: TriBodyStore) -> dict[str, Any]:
    """Fill missing/invalid companies buckets without changing role counts or totals."""
    from .quota_policy import writer

    tokens_path = store.tokens_path
    with writer(tokens_path, blocking=True):
        raw = _read_json(tokens_path, {})
        raw = raw if isinstance(raw, dict) else {}
        series = raw.get("series")
        series = series if isinstance(series, list) else []
        ledger_dates = {
            row.get("date") for row in series
            if isinstance(row, dict) and isinstance(row.get("date"), str)
        }
        pending = [
            row for row in series
            if isinstance(row, dict) and not is_migrated_companies(row)
        ]
        updated = 0
        unchanged = 0
        new_series: list[Any] = []
        if pending:
            evidence = _collect_evidence(store, raw, ledger_dates)
            by_date: dict[str, list[dict[str, Any]]] = {}
            for item in evidence.values():
                by_date.setdefault(item["date"], []).append(item)
        else:
            by_date = {}
        attributed_dates: set[str] = set()
        for row in series:
            if not isinstance(row, dict):
                new_series.append(row)
                continue
            item = dict(row)
            total = _row_total(row)
            if is_migrated_companies(row):
                unchanged += 1
                new_series.append(item)
                continue
            date_text = row.get("date")
            if not isinstance(date_text, str) or date_text in attributed_dates:
                companies = empty_companies()
                companies["unknown"] = total
            else:
                companies = _attribute_day(row, by_date.get(date_text, []))
                attributed_dates.add(date_text)
            item["companies"] = companies
            item["companies_version"] = COMPANIES_VERSION
            updated += 1
            new_series.append(item)
        if pending:
            raw["series"] = new_series
            _atomic_write_json(tokens_path, raw)
        return {
            "ok": True,
            "days": len(series),
            "updated": updated,
            "unchanged": unchanged,
        }
