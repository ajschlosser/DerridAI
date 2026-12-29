# This file is part of DerridAI, a cELF-compliant research workspace
# Copyright © 2026  Aaron John Schlosser, PhD
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Multi-pass metadata enrichment: conflict resolution and cross-pass learning.

Why: a later enrichment pass may disagree with what an earlier pass (or the
reviewer) already settled. The rules here decide, without an LLM, whether to
replace, keep, or keep both values, and distill both reviewer decisions and
unreviewed last-pass inferences into advisory context for the next pass.
How: pure functions plus a small JSON-backed store for learning that is
generalizable across builds. Nothing here touches provider calls or records on
disk, so the rules are unit-testable in isolation.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

from .experiment import is_gold
from .field_assertions import (
    current_assertion_by_name,
    current_assertions,
    migrate_record_assertions,
)
from .semantic_identity import SAME_RELATIONS
from .semantic_identity_registry import compare_field_values

HUMAN_OWNED_STATUSES = frozenset({"human_confirmed", "human_override", "confirmed_absent"})
MAX_PASSES = 10
# A proposal at or above this confidence may replace a weaker value. It mirrors
# the profile's ``min_metadata_confidence`` auto-fill floor.
REPLACE_CONFIDENCE = 0.75
# The winner must also lead by this much, otherwise the model is too unsure to
# adjudicate between the two values and both are kept for the reviewer.
DECISION_MARGIN = 0.10
# Only fields whose values are corpus-independent conventions are shared across
# builds. Names (speaker, position holder, target) are specific to one corpus.
GENERALIZABLE_FIELDS = ("discourse_role", "region_type")
# Within one build, the next pass may also see last-pass inferences on these
# fields (including names). They stay advisory and never enter the global store.
PASS_LEARNING_FIELDS = (
    "discourse_role",
    "region_type",
    "primary_text",
    "speaker",
    "position_holder",
    "stance",
    "proposition_status",
)
PRIOR_PASS_MIN_RECORDS = 2
PRIOR_PASS_MIN_CONFIDENCE = 0.65
MAX_INFERRED_FIELDS = 8
MAX_DISPUTED_FIELDS = 8
GLOBAL_PROMOTION_MIN_BUILDS = 2
GLOBAL_PROMOTION_MIN_CONFIRMATIONS = 2

# The model's self-reported certainty about a classification. It is telemetry about
# the value, not a scholarly value, so a pass never disputes or replaces it.
CONFIDENCE_FIELDS = frozenset({"attribution_confidence", "semantic_classification_confidence"})
NUMBER_TOLERANCE = 0.05
LIST_OVERLAP = 0.6

Resolution = Literal["keep_existing", "replace", "keep_both"]


def _normalized(item: Any) -> str:
    text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
    return " ".join(text.casefold().split())


def same_value(old: Any, new: Any) -> bool:
    """True when a proposal restates the existing value closely enough that it is not a disagreement.

    Wording, case and spacing differences, a numeric wobble, and a list that shares
    most of its items are agreement. Reviewers should only see real disagreements.
    """
    if old == new:
        return True
    if isinstance(old, (int, float)) and isinstance(new, (int, float)) and not isinstance(old, bool) and not isinstance(new, bool):
        return abs(float(old) - float(new)) <= NUMBER_TOLERANCE
    if isinstance(old, str) and isinstance(new, str):
        return _normalized(old) == _normalized(new)
    if isinstance(old, list) and isinstance(new, list):
        left, right = {_normalized(item) for item in old}, {_normalized(item) for item in new}
        return bool(left | right) and len(left & right) / len(left | right) >= LIST_OVERLAP
    return False


def _confidence(info: dict[str, Any]) -> float | None:
    value = info.get("confidence")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def resolve_conflict(existing_info: dict[str, Any], new_info: dict[str, Any]) -> Resolution:
    """Decide what to do when a pass proposes a different value than the current one.

    Human-owned values always win. Otherwise the pass decides only when the
    confidences clearly separate; anything closer is left to the reviewer with
    both values retained.
    """
    if str(existing_info.get("status") or "") in HUMAN_OWNED_STATUSES:
        return "keep_existing"
    new_conf = _confidence(new_info)
    old_conf = _confidence(existing_info)
    # A value left "unresolved" only because an earlier pass disputed it still
    # carries its original confidence and must be judged against it.
    existing_settled = str(existing_info.get("status") or "") not in {"unresolved", "invalid", ""} or existing_info.get("reason_code") == "llm_disagreement"
    if new_conf is None:
        return "keep_both"
    if new_conf >= REPLACE_CONFIDENCE and (not existing_settled or old_conf is None or new_conf - old_conf >= DECISION_MARGIN):
        return "replace"
    if old_conf is not None and existing_settled and old_conf - new_conf >= DECISION_MARGIN:
        return "keep_existing"
    return "keep_both"


def _review_relation(schema: Any, record: dict[str, Any], field: str, proposed: Any, chosen: Any, stored: Any = None, registry_for: Any = None) -> str:
    """How a reviewer's value relates to the proposal it replaced.

    A relation persisted at review time wins, so a later equivalence version never
    reinterprets a past decision; older rows are compared now under the field's policy.
    """
    if stored in {"exact", "equivalent", "different", "unknown"}:
        return str(stored)
    if schema is None:
        return "exact" if proposed == chosen else "different"
    registry = registry_for(record) if registry_for else None
    return compare_field_values(schema, field, proposed, chosen, record=record, registry=registry).relation


def _latest_decision(record: dict[str, Any], field: str) -> dict[str, Any]:
    for decision in reversed(record.get("metadata_decisions") or []):
        if isinstance(decision, dict) and decision.get("field") == field:
            return decision
    return {}


def learn_from_review(records: list[dict[str, Any]], schema: Any = None, registry_for: Any = None) -> dict[str, Any]:
    """Summarize how reviewers treated values proposed by enrichment passes.

    Returns per-field accepted/rejected tallies and a few rejected proposals to
    show the next pass as things not to repeat. Only reviewer decisions count;
    a value nobody has looked at teaches nothing. With the build's ``schema``,
    an equivalent restatement counts as accepted, only a different value is a
    rejection, and an unknown one counts as neither.
    """
    stats: dict[str, dict[str, int]] = {}
    rejected: dict[str, list[dict[str, Any]]] = {}

    def tally(field: str, relation: str, record: dict[str, Any], proposed: Any) -> None:
        if relation == "unknown":
            return
        accepted = relation in SAME_RELATIONS
        bucket = stats.setdefault(field, {"accepted": 0, "rejected": 0})
        bucket["accepted" if accepted else "rejected"] += 1
        if not accepted and proposed not in (None, "", []):
            examples = rejected.setdefault(field, [])
            if len(examples) < 4:
                examples.append({
                    "record_id": str(record.get("record_id") or ""),
                    "rejected_value": proposed,
                    "chosen_value": record.get(field),
                })

    for record in records:
        if is_gold(str(record.get("record_id") or "")):
            continue
        migrate_record_assertions(record)
        decided: set[str] = set()
        for turned_down in record.get("llm_rejections") or []:
            if isinstance(turned_down, dict) and turned_down.get("field"):
                field = str(turned_down["field"])
                decided.add(field)
                chosen = turned_down.get("chosen_value")
                relation = _review_relation(schema, record, field, turned_down.get("rejected_value"), chosen, turned_down.get("equivalence_relation"), registry_for)
                tally(field, relation, {**record, field: chosen}, turned_down.get("rejected_value"))
        for dispute in record.get("metadata_disputes") or []:
            if not isinstance(dispute, dict):
                continue
            field = str(dispute.get("field") or "")
            assertion = current_assertion_by_name(record, field)
            if not field or assertion is None or assertion.authority_status not in {"human_confirmed", "human_override"}:
                continue
            decided.add(field)
            tally(field, _review_relation(schema, record, field, dispute.get("proposed"), record.get(field), registry_for=registry_for), record, dispute.get("proposed"))
        for entry in record.get("metadata_enrichment_history") or []:
            for field in (entry.get("added_fields") or []) if isinstance(entry, dict) else []:
                field = str(field)
                assertion = current_assertion_by_name(record, field)
                if field in decided or assertion is None or assertion.authority_status not in {"human_confirmed", "human_override"}:
                    continue
                decided.add(field)
                stored = _latest_decision(record, field).get("equivalence_relation")
                if assertion.authority_status == "human_confirmed" and assertion.derivation_method == "model":
                    relation = "exact"
                elif stored in {"equivalent", "unknown"}:
                    relation = str(stored)
                else:
                    relation = "different"
                tally(field, relation, record, (assertion.legacy_metadata or {}).get("llm_value"))
    return {"field_stats": stats, "rejected_examples": rejected}


def learn_from_pass(records: list[dict[str, Any]], schema: Any = None, registry_for: Any = None) -> dict[str, Any]:
    """Summarize the last enrichment pass for the next one, including unreviewed inferences.

    Reviewer decisions still win: they occupy ``field_stats`` / ``rejected_examples``.
    Values the previous pass wrote as ``model_inferred`` on two or more records, at or
    above the 65% auto-fill floor, become ``prior_pass.inferred_conventions``. Those
    are working conventions for this build only; they are not treated as confirmed
    and are omitted for any field a reviewer has already judged on any record.

    The summary is computed as one per-record contribution folded in row order (see
    ``_pass_learning_contribution``); ``cached_pass_learning`` reuses those
    contributions across calls without changing this output.
    """
    return _fold_pass_contributions([
        _pass_learning_contribution(record, schema, registry_for) for record in records
    ])


# Bump when a contribution's shape or meaning changes; the cache context key
# includes it, so entries produced by older code can never be served.
PASS_LEARNING_CONTRIBUTION_VERSION = 1

# Heavy record keys pass learning never reads. Every one is a member of
# field_assertions._NON_ASSERTION_FIELDS, so record migration never treats it as a
# field value, and no learn_from_pass path consults it. Excluding them keeps
# per-task observation writes (editorial memory use, execution ledger) and large
# structural payloads from invalidating a contribution that cannot depend on them.
# The text itself is excluded from the dump but represented by its own digest:
# registry_for_record's Document Intelligence binding check hashes the Record's
# text, so a text change must invalidate the entry.
_FINGERPRINT_EXCLUDED_RECORD_KEYS = frozenset({
    "text",
    "nlp_candidates",
    "source_extracted_text",
    "source_spans",
    "editorial_memory_used",
    "metadata_execution_ledger",
    "text_touchup_proposal",
})


def pass_learning_record_fingerprint(record: dict[str, Any]) -> str:
    """Content fingerprint of everything a Record contributes to pass learning.

    Covers the state ``learn_from_pass`` consumes: assertions and their selectors,
    decisions, rejections, disputes, enrichment history, pass-learning field values,
    language, the DI projection, the record revision, and the text digest used by the
    DI binding check. Heavy keys pass learning never reads are excluded so unrelated
    writes do not invalidate a cached contribution.

    The slim dump serializes with ``sort_keys``; a Record whose nested dict mixes
    key types (only possible for in-memory Records never sourced from JSON) raises
    ``TypeError`` here. JSON-stored Records cannot produce such shapes.
    """
    slim = {key: value for key, value in record.items() if key not in _FINGERPRINT_EXCLUDED_RECORD_KEYS}
    slim["text"] = hashlib.sha256(str(record.get("text") or "").encode("utf-8")).hexdigest()
    return hashlib.sha256(json.dumps(slim, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _pass_learning_contribution(
    record: dict[str, Any], schema: Any = None, registry_for: Any = None,
) -> dict[str, Any]:
    """The exact share one Record contributes to the ``learn_from_pass`` aggregate.

    The reviewer-decision part is computed by ``learn_from_review`` on this Record
    alone, so the tallies cannot drift from it; its four-example cap applies here per
    Record and again at fold time, and concatenating per-Record example lists in row
    order reproduces the aggregate's cap exactly. Gold Records skip the tallies
    (inside ``learn_from_review``) but still contribute judged fields, candidates,
    and disputes, mirroring the gold-agnostic loops of ``learn_from_pass``; they are
    migrated here exactly as those loops migrated them.
    """
    review = learn_from_review([record], schema, registry_for)
    migrate_record_assertions(record)
    judged_fields = [
        str(assertion.field_name)
        for assertion in current_assertions(record)
        if assertion.authority_status in {"human_confirmed", "human_override"}
        or assertion.value_status == "confirmed_absent"
    ]
    candidates: dict[str, dict[str, Any]] = {}
    for field in PASS_LEARNING_FIELDS:
        assertion = current_assertion_by_name(record, field)
        if (
            assertion is None
            or assertion.derivation_method != "model"
            or assertion.authority_status != "unreviewed"
            or assertion.value_status != "present"
        ):
            continue
        confidence = assertion.confidence
        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or float(confidence) < PRIOR_PASS_MIN_CONFIDENCE:
            continue
        value = record.get(field)
        if value in (None, "", []):
            continue
        candidates[field] = {
            "key": json.dumps(value, ensure_ascii=False, sort_keys=True),
            "value": value,
            "confidence": float(confidence),
        }
    disputed: dict[str, int] = {}
    for dispute in record.get("metadata_disputes") or []:
        if not isinstance(dispute, dict):
            continue
        field = str(dispute.get("field") or "")
        if field:
            disputed[field] = disputed.get(field, 0) + 1
    return {
        "version": PASS_LEARNING_CONTRIBUTION_VERSION,
        "stats": review["field_stats"],
        "rejected": review["rejected_examples"],
        "judged_fields": judged_fields,
        "candidates": candidates,
        "disputed": disputed,
    }


def _fold_pass_contributions(contributions: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge per-Record contributions into exactly the ``learn_from_pass`` aggregate.

    Folding in row order reproduces the aggregate's dict insertion order (which
    decides the best-value tie-break and the stable sort), the four-example cap on
    rejected examples, and the judged-field suppression of pass-learning candidates.

    Returned example dicts are copies, so a consumer mutating them cannot corrupt
    cached contributions. Aggregated bucket ``value`` entries still alias the
    contributing candidate's value: primitives are immutable, but consumers must
    not mutate container values in place (the production prompt assembly
    deep-copies before any edit).
    """
    stats: dict[str, dict[str, int]] = {}
    rejected: dict[str, list[dict[str, Any]]] = {}
    judged: set[str] = set()
    for contribution in contributions:
        for field, bucket in contribution["stats"].items():
            target = stats.setdefault(field, {"accepted": 0, "rejected": 0})
            target["accepted"] += int(bucket["accepted"])
            target["rejected"] += int(bucket["rejected"])
        for field, examples in contribution["rejected"].items():
            target = rejected.setdefault(field, [])
            for example in examples:
                if len(target) < 4:
                    # Copy: contributions are shared across folds via the cache.
                    target.append(dict(example))
        judged.update(contribution["stats"].keys())
        judged.update(contribution["judged_fields"])
    counts: dict[str, dict[str, dict[str, Any]]] = {}
    disputed: dict[str, int] = {}
    for contribution in contributions:
        for field, candidate in contribution["candidates"].items():
            if field in judged:
                continue
            bucket = counts.setdefault(field, {}).setdefault(
                candidate["key"], {"value": candidate["value"], "records": 0, "confidence_sum": 0.0},
            )
            bucket["records"] += 1
            bucket["confidence_sum"] += float(candidate["confidence"])
        for field, count in contribution["disputed"].items():
            disputed[field] = disputed.get(field, 0) + count
    inferred: list[tuple[int, str, dict[str, Any]]] = []
    for field, values in counts.items():
        best = max(values.values(), key=lambda item: (int(item["records"]), float(item["confidence_sum"])))
        if int(best["records"]) >= PRIOR_PASS_MIN_RECORDS:
            inferred.append((int(best["records"]), field, {
                "value": best["value"],
                "records": int(best["records"]),
                "mean_confidence": round(float(best["confidence_sum"]) / int(best["records"]), 3),
            }))
    inferred.sort(key=lambda item: item[0], reverse=True)
    return {
        "field_stats": stats,
        "rejected_examples": rejected,
        "prior_pass": {
            "inferred_conventions": {field: payload for _, field, payload in inferred[:MAX_INFERRED_FIELDS]},
            "disputed_fields": dict(sorted(disputed.items(), key=lambda item: item[1], reverse=True)[:MAX_DISPUTED_FIELDS]),
        },
    }


class PassLearningContributionCache:
    """Bounded, thread-safe cache of per-Record pass-learning contributions.

    Entries are keyed by (context key, Record fingerprint). The context key
    namespaces by the schema and alias-set identity that equivalence comparisons
    consult; the fingerprint covers the Record's pass-learning-relevant content, so
    a Record written since the last fold can never be served a stale entry. When a
    build has more Records than ``max_entries``, the LRU degrades toward
    recomputation — a performance fallback to the direct path, never a correctness
    one.

    The bound is on entry count, not bytes: measured at +13.6 MB RSS for 8,192
    entries of realistic scholarly Records, with a larger worst case (~+69 MB)
    when a pass-learning field value such as ``primary_text`` carries unreviewed
    inference text. Eviction frees the retained structures.
    """

    def __init__(self, max_entries: int = 8192) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._max_entries = max(1, int(max_entries))

    def get(self, context_key: str, fingerprint: str) -> dict[str, Any] | None:
        key = (context_key, fingerprint)
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(self, context_key: str, fingerprint: str, contribution: dict[str, Any]) -> None:
        key = (context_key, fingerprint)
        with self._lock:
            self._entries[key] = contribution
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class RecordFingerprintMemo:
    """Bounded, thread-safe reuse of per-Record pass-learning fingerprints.

    Fingerprinting a Record serializes everything pass learning consumes. An
    enrichment pass asks for it once per Record per task, which is quadratic
    across a book-length build even when every contribution is cached. The
    caller brackets its Rows load with two snapshots of the repository's
    per-Record write counter: a Record whose counter is equal in both was not
    written during the load, so a memo entry validated against that counter
    proves the loaded row is the content the entry was made from, and its
    fingerprint is reused. A Record whose counter moved inside the window has
    ambiguous content and is recomputed without storing, so an entry validated
    against the old token can never validate newer content. Any mismatch,
    unknown Record, or missing counter falls back to computing, so the memo
    can only ever skip work, never decide it.

    Entries are small — a counter and a digest — and bounded like the
    contribution cache; eviction degrades toward recomputation, never toward
    a stale answer. The memo is keyed by Record id, so a caller that shares a
    build's Records must keep one memo per build.
    """

    def __init__(self, max_entries: int = 8192) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[int, str]] = OrderedDict()
        self._max_entries = max(1, int(max_entries))

    def get(self, record_id: str, token: int) -> str | None:
        with self._lock:
            entry = self._entries.get(record_id)
            if entry is None or entry[0] != token:
                return None
            self._entries.move_to_end(record_id)
            return entry[1]

    def put(self, record_id: str, token: int, fingerprint: str) -> None:
        with self._lock:
            self._entries[record_id] = (token, fingerprint)
            self._entries.move_to_end(record_id)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def cached_pass_learning(
    records: list[dict[str, Any]],
    *,
    schema: Any = None,
    registry_for: Any = None,
    cache: PassLearningContributionCache | None = None,
    context_key: str = "",
    fingerprint_memo: RecordFingerprintMemo | None = None,
    write_tokens: dict[str, int] | None = None,
    write_tokens_after: dict[str, int] | None = None,
) -> dict[str, Any]:
    """``learn_from_pass`` that reuses per-Record contributions across calls.

    Output is identical to calling ``learn_from_pass`` on the same Records. With a
    ``cache``, each Record's contribution is reused when its content fingerprint and
    the context key match a stored entry, and computed and stored otherwise. This
    turns a full rescan of every Record per enrichment task into per-task
    fingerprinting plus a cheap fold.

    ``fingerprint_memo`` with both token snapshots removes the remaining
    per-task fingerprint work: a Record whose write counter was equal in both
    snapshots was not written during the load, so its memoized fingerprint is
    reused without re-serializing the Record. Two snapshots bracket the load:
    the counter can only move forward, so equal-before-and-after proves no
    committed write touched the Record between them and the loaded row is
    consistent with the token the memo entry was validated against. A Record
    whose counter moved inside the window has ambiguous content and is
    recomputed without storing, so an entry validated against the old token is
    never reused for newer content. A single snapshot cannot establish any of
    this, so passing only ``write_tokens`` disables memo reuse entirely.
    Records without an id, and snapshots without their entry, fall back to
    computing.

    The fold copies rejected examples, but aggregated bucket ``value`` entries
    still alias the contributing candidate's value; the production consumer
    (prompt assembly in ``corpus_metadata_enrichment_execution``) deep-copies
    before any edit either way.

    Migration side-effect note: the direct aggregate migrated each passed row
    once per loop that touched it (up to three; twice for gold Records, which
    ``learn_from_review`` skips), while this path migrates a Record exactly once
    on a cache miss and not at all on a hit. Migration is output-idempotent and
    ``learn_from_pass`` never reads its side effects; task rows are freshly
    decoded copies that no caller retains, so the call-count difference is
    unobservable.
    """
    contributions: list[dict[str, Any]] = []
    memo_active = (
        fingerprint_memo is not None
        and write_tokens is not None
        and write_tokens_after is not None
    )
    for record in records:
        fingerprint: str | None = None
        token: int | None = None
        stable = False
        record_id = str(record.get("record_id") or "")
        if memo_active and record_id:
            before = int(write_tokens.get(record_id) or 0)
            after = int(write_tokens_after.get(record_id) or 0)
            if before == after:
                # Counter unmoved across the load: the loaded row matches the
                # token the memo entry (if any) was validated against.
                stable = True
                token = after
                fingerprint = fingerprint_memo.get(record_id, token)
        if fingerprint is None:
            fingerprint = pass_learning_record_fingerprint(record)
            if stable and token is not None:
                # Only stable windows may enter the memo: an entry whose token
                # moved during the load would validate against ambiguous content.
                fingerprint_memo.put(record_id, token, fingerprint)
        contribution = cache.get(context_key, fingerprint) if cache is not None else None
        if contribution is None or contribution.get("version") != PASS_LEARNING_CONTRIBUTION_VERSION:
            contribution = _pass_learning_contribution(record, schema, registry_for)
            if cache is not None:
                cache.put(context_key, fingerprint, contribution)
        contributions.append(contribution)
    return _fold_pass_contributions(contributions)


class GlobalLearningStore:
    """Conventions confirmed independently in several builds, shared with new ones."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "observations": {}}
        return data if isinstance(data, dict) and isinstance(data.get("observations"), dict) else {"version": 1, "observations": {}}

    def observe(self, build_id: str, conventions: dict[str, Any]) -> None:
        """Record a build's local conventions; only generalizable fields are kept."""
        with self._lock:
            data = self._read()
            for field, convention in conventions.items():
                if field not in GENERALIZABLE_FIELDS or not isinstance(convention, dict):
                    continue
                key = json.dumps(convention.get("value"), ensure_ascii=False, sort_keys=True)
                entry = data["observations"].setdefault(field, {}).setdefault(key, {"value": convention.get("value"), "builds": {}})
                entry["builds"][build_id] = int(convention.get("confirmed_records") or 0)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False, indent=2)
                os.replace(tmp_name, self.path)
            finally:
                Path(tmp_name).unlink(missing_ok=True)

    def conventions(self, *, exclude_build_id: str = "") -> dict[str, Any]:
        """Return the top promoted convention per field, judged on other builds only."""
        with self._lock:
            data = self._read()
        promoted: dict[str, Any] = {}
        for field, values in data["observations"].items():
            best: tuple[int, Any] | None = None
            for entry in values.values():
                builds = {bid: n for bid, n in (entry.get("builds") or {}).items() if bid != exclude_build_id and n >= GLOBAL_PROMOTION_MIN_CONFIRMATIONS}
                if len(builds) >= GLOBAL_PROMOTION_MIN_BUILDS:
                    total = sum(builds.values())
                    if best is None or total > best[0]:
                        best = (total, entry.get("value"))
            if best is not None:
                promoted[field] = {"value": best[1], "confirmed_records": best[0], "scope": "global"}
        return promoted
