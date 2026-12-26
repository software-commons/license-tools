"""Adaptive custom-license specification and evidence-gated draft generation.

The questionnaire elicits intent. It does not turn unqualified legal prose into
facts. The separate clause library is the sole authority for emitted legal text.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from typing import Mapping
from zipfile import ZipFile, ZipInfo, ZIP_STORED

from license_index.clause_library import ClauseLibrary, _plain, _render_clause_text
from .li_install import write_license
from license_index.records import encode
from .selection_engine import SelectionSession
from license_index.criteria import (SelectionAnswer, _context_comparisons, _evaluate_one,
                               _question_direction, _required_context)


from license_index.composition import (
    Composition,
    GenerationError,
    _CATEGORY_CHOICES,
    _authority_notice,
    _available_package_cores,
    _check,
    _normalize,
    _parameter_applies,
    _validate_parameter,
    offered_contexts as offered_contexts,
    scope_package_guidance as scope_package_guidance,
    wording_options,
)


def _draft_comparison_choices(spec, definitions):
    """Expand intentional category omissions for comparison only."""
    choices = [row for row in spec["decisions"] if row["decision"] != "no_preference"]
    omitted = {row["category"] for row in spec.get("category_decisions", ())
               if row["decision"] == "explicit_absence"}
    if not omitted:
        return choices
    affected = [item for item in definitions if item.category in omitted]
    _check({item.category for item in affected} == omitted,
            "draft omission has no corresponding comparison attributes")
    _check(not {item.id for item in affected}.intersection(row["attribute"] for row in choices),
            "draft comparison has an individual choice in an omitted category")
    return choices + [{"attribute": item.id, "decision": "explicit_absence",
                       "parameters": {}, "omitted_category": item.category}
                      for item in affected]


def _label_bucket(facts, decision):
    if not facts:
        return "missing"
    if len(facts) > 1:
        return "multiple"
    if facts[0].state in {"unresolved", "not_addressed"}:
        return facts[0].state
    return "matching" if facts[0].state == decision else "other_label"


def _draft_search_gaps(snapshot, choices):
    """Explain an empty search without treating missing evidence as disagreement."""
    population = [c for c in snapshot.candidates if c.kind == "license" and c.state == "active"]
    matching, counts, manual = {}, {}, []
    for row in sorted(choices, key=lambda r: r["attribute"]):
        key, decision = row["attribute"], row["decision"]
        if row["parameters"] or decision == "conditional":
            manual.append(key)
            continue
        totals = dict(matching=0, missing=0, multiple=0, unresolved=0,
                      not_addressed=0, other_label=0)
        matching[key] = set()
        for candidate in population:
            bucket = _label_bucket(candidate.facts.get(key, ()), decision)
            if bucket == "matching":
                matching[key].add(candidate.id)
            totals[bucket] += 1
        counts[key] = {"decision": decision, **totals}

    # Deletion yields one inclusion-minimal empty intersection, not necessarily
    # the smallest. Keep individually unmatched labels separate from joint gaps.
    joint = [key for key in matching if matching[key]]
    if joint and not set.intersection(*(matching[key] for key in joint)):
        for key in tuple(joint):
            if not set.intersection(*(matching[k] for k in joint if k != key)):
                joint.remove(key)
    else:
        joint = []
    # Every searchable subset occurs inside at least one edition's label
    # set. Keep only maximal observed sets, avoiding a powerset search.
    # For these sets the frequency is also the exact find_terms row count:
    # no edition matches a strict superset to add to that count.
    observed = Counter(tuple(key for key, ids in matching.items() if candidate.id in ids)
                       for candidate in population)
    requested = set(matching) | set(manual)
    subsets = []
    covered = []
    for keys in sorted(observed, key=lambda group: (-len(group), group)):
        if not keys:
            continue
        group = set(keys)
        if group == requested:
            break
        if any(group <= existing for existing in covered):
            continue
        covered.append(group)
        subsets.append({"attributes": list(keys), "editions": observed[keys],
                        "outside_subset": sorted(requested - group)})
    return {"knowledge_revision": snapshot.revision,
            "knowledge_qualification": snapshot.qualification,
            "active_editions": len(population), "manual_review": manual,
            "inspection_subsets": subsets,
            "label_counts": counts, "unmatched_combination": joint,
            "note": "Counts compare individual labels only. Scope and conditions can differ. "
                    "An empty search does not prove incompatibility or rule out an edition."}


def _unmatched_draft_dimensions(facts, context):
    """Different free-text labels can overlap. Require review without inferring conflict."""
    return sorted({name for fact in facts for name, value in context.items()
                   if fact.applicability.get(name, fact.scope.get(name)) != value})


_DRAFT_SEARCH = {
    "mark_changes": re.compile(r"changed-file notice|notice identifying that file as changed"),
    "patent_grant": re.compile(r"\bpatents?\b"),
    "trademark_use": re.compile(r"\b(?:trade[ -]?marks?|marks for promotion)\b"),
    "promotional_name_use": re.compile(r"\bnames? (?:or marks )?for promotion\b"),
}


def _draft_wording_locations(evidence, clauses, key):
    """Locate literal wording only. Never assign a decision or interpret a clause."""
    pattern = _DRAFT_SEARCH.get(key)
    if pattern is None:
        return []
    locations = []
    for unit in evidence:
        if clauses[unit["id"]]["variables"]:
            continue  # Author-supplied values are not clause wording.
        offset = unit["license_utf8_range"]["start"]
        for line in unit["rendered_text"].split("\n"):
            raw = line.encode("utf-8")
            if pattern.search(line.casefold()):
                locations.append({"clause_id": unit["id"], "version": unit["version"],
                                  "start": offset, "end": offset + len(raw),
                                  "sha256": sha256(raw).hexdigest(), "text": line})
            offset += len(raw) + 1
    return locations


def _additional_permissions(effects, choices):
    """Keep rendered permissions separate from the author's decisions."""
    extra = {}
    for effect in effects:
        key = effect["attribute"]
        if key not in choices:
            extra.setdefault(key, []).append(effect["id"])
    return extra


def _search_disclosures(extra, decisions):
    return {"additional_permissions": [
        {"attribute_id": key, "rendered_permission": "permit", "effect_ids": extra[key],
         "searched": key in decisions} for key in sorted(extra)]} if extra else {}


def _draft_comparison_candidates(snapshot, spec, *, attributes=None, effects=()):
    """Find editions worth inspecting, without creating an equivalence record."""
    _check(snapshot.revision == spec["knowledge_revision"],
            "draft and search use different knowledge releases")
    choices = _draft_comparison_choices(spec, snapshot.definitions)
    extra = _additional_permissions(effects, {r["attribute"] for r in choices})
    if attributes is not None:
        _check(isinstance(attributes, (list, tuple)) and attributes
               and all(isinstance(key, str) and key for key in attributes)
               and len(set(attributes)) == len(attributes),
               "choose one or more distinct draft attributes")
        selected = set(attributes)
        omitted = sorted(r["attribute"] for r in choices if r["attribute"] not in selected)
        choices = [r for r in choices if r["attribute"] in selected]
        choices.extend({"attribute": key, "decision": "permit", "parameters": {}}
                       for key in sorted(selected.intersection(extra)))
        missing = selected.difference(r["attribute"] for r in choices)
        _check(not missing, "no explicit active decision or rendered permission for " + ", ".join(sorted(missing)))
        complex_choices = sorted(r["attribute"] for r in choices
                                 if r["parameters"] or r["decision"] == "conditional")
        _check(not complex_choices, "compare conditions or parameters directly for "
               + ", ".join(complex_choices))
    decisions = {r["attribute"]: r["decision"] for r in choices}
    # A bare conditional label can denote either a permission or a
    # restriction. An unanswered condition is not a discovery criterion.
    if not decisions or any(r["parameters"] or r["decision"] == "conditional" for r in choices):
        return None
    rows = []
    for candidate in snapshot.candidates:
        if candidate.kind != "license" or candidate.state != "active":
            continue
        # Missing, mixed-scope and incomplete evidence must not receive credit.
        if not all(_label_bucket(candidate.facts.get(key, ()), choice) == "matching"
                   for key, choice in decisions.items()):
            continue
        unmatched = {key: dims for key in sorted(decisions)
                     if (dims := _unmatched_draft_dimensions(candidate.facts[key], spec.get("context", {})))}
        # Preserve the author's search. A broad grant may also cover
        # skipped topics, which are separate checks on the rendered text.
        checks = {key: _label_bucket(candidate.facts.get(key, ()), "permit")
                  for key in sorted(extra) if attributes is None}
        rows.append({"id": candidate.id, "name": candidate.name,
                     **({"included_permission_labels": checks} if checks else {}),
                     **({"unmatched_draft_dimensions": unmatched} if unmatched else {}),
                     "check_context": sorted({dim for key in decisions
                                              for dim in _required_context(candidate.facts[key][0])}),
                     "check_conditions": sorted(key for key in decisions
                                                if candidate.facts[key][0].conditions)})
    disclosures = _search_disclosures(extra, decisions)
    if attributes is not None:
        return {"attributes": sorted(decisions), "outside_search": omitted, **disclosures,
                **({"search_gaps": _draft_search_gaps(snapshot, choices)} if not rows else {}),
                "knowledge_revision": snapshot.revision,
                "knowledge_qualification": snapshot.qualification,
                "profiles": sorted(rows, key=lambda r: (r["name"].casefold(), r["id"])),
                "note": "Only the requested labels were checked. Other choices may conflict. "
                        "Inspect conditions and scope before relying on any term. "
                        "This search does not establish equivalence, suitability or reuse rights."}
    if not rows:
        return None
    return {"attributes": sorted(decisions), **disclosures,
            "profiles": sorted(rows, key=lambda r: (r["name"].casefold(), r["id"])),
            "note": "Only the recorded labels for your explicit choices agree. Check scope, "
                    "conditions, other provisions and unanswered questions before choosing. "
                    "This search does not establish equivalence, suitability or reuse rights."}


def _compare_generation_profile(spec, profile, definitions=()):
    """Keep every scoped observation separate from the requested draft choices."""
    _check(spec["knowledge_revision"] == profile["knowledge_revision"],
            "draft and comparison profile use different knowledge releases")
    cells = {cell["attribute_id"]: cell for cell in profile["cells"]}
    rows = []
    for decision in _draft_comparison_choices(spec, definitions):
        key = decision["attribute"]
        _check(key in cells, f"unknown draft comparison attribute: {key}")
        cell = cells[key]
        row = {**cell, "draft_decision": decision["decision"],
               "draft_parameters": decision["parameters"]}
        if "omitted_category" in decision:
            row["omitted_category"] = decision["omitted_category"]
        rows.append(row)
    # Draft decisions and clauses do not establish the effect of a separate
    # activity or notice provision. Keep the draft side empty for those topics.
    comparisons = {key: _context_comparisons({}, profile, field=field)
                   for key, field in (("context_comparisons", "context_terms"),
                                      ("version_comparisons", "version_elections"))
                   if profile.get(field)}
    return {**{k: v for k, v in profile.items() if k not in {"cells", "coverage_note"}},
            **comparisons,
            "draft_context": spec["context"], "decisions": rows,
            "note": "Explicit choices include every attribute in a deliberately omitted category. "
                    "Check each scope, condition "
                    "and limitation. Equal labels do not establish equivalence, compatibility "
                    "or permission to reuse wording."}


class GenerationSession(Composition):
    """Edit, compare, checkpoint and install reviewed drafts."""

    @classmethod
    def from_snapshot(cls, snapshot, library: ClauseLibrary, *, allow_synthetic=False,
                      category_prompts=None):
        return cls(snapshot, library, allow_synthetic=allow_synthetic,
                   category_prompts=category_prompts)

    def _parameter_question(self, identifier, name, parameter):
        question = {"id": f"parameter:{identifier}:{name}", "kind": "parameter",
                    "category": self.by_id[identifier].category,
                    "text": parameter["prompt"], "attribute": identifier,
                    "parameter": name, "type": parameter["type"],
                    "reason": parameter.get("reason", "This detail is needed to express your choice.")}
        if (identifier, name) == ("special_exception", "affected_restriction"):
            question["exception_targets"] = [
                {"reference": f"attribute:{key}", "question": self.by_id[key].question,
                 "decision": decision}
                for key, decision in self._exception_targets(self._active_records()).items()]
        return question

    def _question(self, definition, *, kind="attribute"):
        return {"id": definition.id, "kind": kind, "category": definition.category,
                **self._wording_links([definition]),
                "text": definition.question, "options": list(definition.options),
                "option_labels": self._option_labels(definition),
                "wording_options": wording_options(self.library, self.context, [definition]),
                "consequences": self._consequences(definition),
                "complexity": definition.complexity}

    def _resolution_links(self, identifiers, *, dependent=None):
        """Offer one shared wording choice for a skipped answer, never override explicit intent."""
        targets = [self.by_id[key] for key in identifiers if key in self.by_id
                   and self.answers.get(key, {}).get("decision") == "no_preference"
                   and self.category_answers.get(self.by_id[key].category) == "specify"]
        if not targets:
            return {}
        links = self._wording_links(targets).get("wording_links", ())
        if len(links) != 1:
            return {}
        link, = links
        proposed = {**self._effective_decisions(), link["attribute"]: link["decision"]}
        if (not self.by_id[link["attribute"]].applies(proposed, self.by_id)
                or (dependent and not self.by_id[dependent].applies(proposed, self.by_id))):
            return {}
        return {"linked_decisions": links}

    def _pending_conditions(self):
        return sorted(key for key, record in self._active_records().items()
                      if record["decision"] == "conditional" and not record["parameters"])

    def _condition_question(self, identifier, reason):
        question = {"id": f"condition:{identifier}", "kind": "condition", "attribute": identifier,
                    "text": "What exact condition or scope should apply to this choice?",
                    "reason": reason}
        if self.knowledge_qualification == "selected-sces" or self.library.synthetic:
            name = f"{identifier}_CONDITION".upper()
            with self.library.composition_guard():
                choices = {value for clause in self.library._applicable_wordings(self.context)
                           if (identifier, "conditional") in clause["expresses"]
                           and name in clause["variables"]
                           and clause["variable_contracts"][name]["kind"] == "enum"
                           for value in clause["variable_contracts"][name]["values"]}
            if choices:
                question["condition_choices"] = sorted(choices)
        return question

    def next_question(self):
        """Select the next applicable question from the shared definitions."""
        self._require_selected_library()
        decisions = self._effective_decisions()
        structural = self._structural_issues()
        if structural:
            issue = structural[0]
            links = {}
            if issue["id"].startswith("inactive-dependent-"):
                *parents, dependent = issue["question_ids"]
                links = self._resolution_links(parents, dependent=dependent)
            return {"id": f"resolve:{issue['id']}", "kind": "resolution",
                    **links,
                    "text": issue["message"], "question_ids": issue["question_ids"],
                    "options": ["revise", "remove"]}
        rules = self.library.matching_rules(self._rule_decisions(), context=self.context)
        # An existing conflict may change which dependent details are needed.
        for rule in rules:
            if rule["kind"] == "contradiction":
                triggers = [attribute for attribute, _ in rule["when"]]
                return {"id": f"resolve:{rule['id']}", "kind": "resolution",
                        "text": rule["message"],
                        "question_ids": self._revision_targets([*rule["question_ids"], *triggers]),
                        "options": ["revise"]}
        for rule in rules:
            if rule["kind"] == "require_answer":
                for identifier in rule["question_ids"]:
                    definition = self.by_id.get(identifier)
                    if definition is None or self._has_effective_answer(identifier):
                        continue
                    if self.category_answers.get(definition.category) != "specify":
                        return {"id": f"resolve:{rule['id']}:category", "kind": "resolution",
                                "text": (rule["message"] + " Review the "
                                         + definition.category.replace("_", " ")
                                         + " category before answering this follow-up."),
                                "question_ids": [f"category:{definition.category}"],
                                "options": ["revise"]}
                    if not definition.applies(decisions, self.by_id):
                        return {"id": f"resolve:{rule['id']}:prerequisite",
                                "kind": "resolution", "text": rule["message"],
                                "question_ids": sorted(set(definition.activate_when)
                                                       | set(definition.activate_any)),
                                "options": ["revise"]}
                    if identifier in self._active_records():
                        # No preference is a valid recorded answer but cannot
                        # satisfy a rule that needs an explicit decision.
                        triggers = [attribute for attribute, _ in rule["when"]]
                        return {"id": f"resolve:{rule['id']}:{identifier}",
                                "kind": "resolution",
                                **self._resolution_links([identifier]),
                                "text": (rule["message"] + " You chose no preference. "
                                         "Set an explicit answer or revise the choice "
                                         "that requires it."),
                                "question_ids": list(dict.fromkeys([identifier, *triggers])),
                                "options": ["revise", "remove"]}
                    question = self._question(definition)
                    question["reason"] = rule["message"]
                    return question
        for identifier, name, parameter in self._pending_parameters():
            return self._parameter_question(identifier, name, parameter)
        for identifier in self._pending_conditions():
            # A dependent answer can describe a different permission or duty.
            # It cannot silently supply the condition on this parent's grant.
            return self._condition_question(identifier, "A conditional provision needs a stated condition.")
        eligible = [definition for definition in self.definitions
                    if self.category_answers.get(definition.category) == "specify"
                    and definition.id not in self._active_records()
                    and definition.applies(decisions, self.by_id)]
        focused = [definition for definition in eligible
                   if definition.category == self.focus_category]
        if focused:
            definition = min(focused, key=lambda item: (item.complexity, item.id))
            return self._question(definition)
        for category in self.categories:
            if category not in self.category_answers:
                members = [item for item in self.definitions if item.category == category]
                return {"id": f"category:{category}", "kind": "category",
                        "category": category,
                        **self._wording_links(members),
                        "wording_options": wording_options(self.library, self.context, members),
                        "text": self.category_prompts.get(
                            category,
                            f"Do you want to set terms about {category.replace('_', ' ')}?"),
                        "options": ["specify", "no_preference", "explicit_absence"],
                        "option_labels": {
                            "specify": "Yes, ask me about this",
                            "no_preference": "No preference; skip details",
                            "explicit_absence": "Deliberately omit provisions in this category"},
                        "complexity": 1}
        if eligible:
            definition = min(eligible, key=lambda item: (item.complexity,
                                                        self.categories.index(item.category), item.id))
            return self._question(definition)
        composition = self._compose(decisions)
        for item in composition["unsupported"]:
            if item.get("kind") == "unresolved-rule-context":
                # Rule scope is checked before any remaining text fields.
                break
            missing = item.get("variables", ())
            if missing:
                name = missing[0]
                source = dict(self._parameter_variable_sources).get(name)
                if source is not None:
                    identifier, parameter = source
                    if parameter == "condition":
                        return self._condition_question(
                            identifier, "The supplied condition is outside the qualified clause choices.")
                    rule = self.by_id[identifier].parameters[parameter]
                    return {"id": f"parameter:{identifier}:{parameter}",
                            "kind": "parameter", "category": self.by_id[identifier].category,
                            "text": rule["prompt"], "attribute": identifier,
                            "parameter": parameter, "type": rule["type"],
                            "reason": "The supplied detail is outside the qualified clause choices."}
                return {"id": f"variable:{name}", "kind": "variable", "variable": name,
                        "text": f"What exact value should appear for {name.replace('_', ' ').lower()}?",
                        "reason": "The selected qualified clause requires this text field."}
        if composition["conflicts"]:
            return {"id": "resolve:composition", "kind": "resolution",
                    "text": composition["conflicts"][0]["reason"],
                    "question_ids": sorted(self._revision_targets(
                        attribute for item in composition["conflicts"]
                        for attribute in item.get("attributes", ()))),
                    "options": ["revise"]}
        if composition["unsupported"]:
            first = composition["unsupported"][0]
            unsupported = composition["unsupported"]
            choices = {item["attribute"] for item in unsupported if "attribute" in item}
            effects, explained = self.library.conflicting_grants(
                unsupported, self._composition_constraints(self._rule_decisions()), self.context)
            reason = first["reason"]
            if effects:
                affected = {key for narrow, parents, _ in effects for key in (narrow, *parents)}
                independent = choices - explained - affected
                choices = affected | independent
                reason = " ".join(dict.fromkeys(message for _, _, message in effects))
                reason += " Review the broader permission or the narrower choice. No answers have changed."
                if independent:
                    reason += " Other choices also lack supported wording. Review them separately."
            targets = self._revision_targets(sorted(choices))
            for item in unsupported:
                targets.extend(self._revision_targets(item.get("different_answers", ())))
                if item.get("kind") == "unresolved-rule-context":
                    targets.extend(self._revision_targets(item.get("question_ids", ())))
            details = []
            if not effects:
                linked = set()
                for item in unsupported:
                    if item.get("kind") == "incomplete-package-profile":
                        targets.extend(item["question_ids"])
                        linked.update((row["attribute"], row["decision"])
                                      for row in item["linked_decisions"])
                if "attribute" in first and "decision" in first:
                    linked.update(self.library.linked_decisions(
                        (first["attribute"], first["decision"]), self._rule_decisions(), self.context))
                for key, value in sorted(linked):
                    definition = self.by_id[key]
                    category = definition.category
                    targets.append(key if self.category_answers.get(category) == "specify"
                                   else f"category:{category}")
                    details.append({"attribute": key, "decision": value,
                                    "question": definition.question,
                                    "label": self._option_labels(definition)[value]})
            omissions = self._omission_conflicts()
            for row in omissions:
                targets.append("category:" + row["category"])
                targets.extend(source["attribute"] for source in row["linked_to"])
            missing, different = self.library.scope_gaps(
                unsupported, self._composition_constraints(self._rule_decisions()), self.context)
            missing.update(key for item in unsupported for key in item.get("missing_context", ()))
            unassessed = sorted({key for item in unsupported for key in item.get("context_dimensions", ())})
            return {"id": "unsupported:composition", "kind": "unsupported",
                    "text": reason, "question_ids": sorted(set(targets)),
                    **({"missing_context": sorted(missing)} if missing else {}),
                    **({"mismatched_context": sorted(different)} if different else {}),
                    **({"unassessed_context": unassessed} if unassessed else {}),
                    **({"linked_decisions": details} if details else {}),
                    **({"omission_conflicts": omissions} if omissions else {}),
                    "options": ["revise", "stop"]}
        for rule in rules:
            if rule["kind"] != "require_attestation":
                continue
            if self._attestation_answer(rule["id"]) == "confirm":
                continue
            if self._attestation_answer(rule["id"]) == "cannot_confirm":
                return {"id": f"unsupported:{rule['id']}", "kind": "unsupported",
                        "text": rule["message"], "question_ids": list(rule["question_ids"]),
                        "options": ["revise", "stop"]}
            effects = self.library.permission_disclosures(
                (row["id"] for row in composition["clauses"]), self.specification())
            notice = _authority_notice(self.context, rule)
            return {"id": f"attestation:{rule['id']}", "kind": "attestation",
                    **({"authority_notice": notice} if notice else {}),
                    "applied_variables": self._applied_variables(composition),
                    **({"permission_effects": effects} if effects else {}),
                    "basis_sha256": self._current_attestation_basis(rule["id"]),
                    "text": rule["message"], "options": ["confirm", "cannot_confirm"],
                    "option_labels": {
                        "confirm": "I confirm this for the named release and listed files",
                        "cannot_confirm": "I cannot confirm this"},
                    "question_ids": list(rule["question_ids"])}
        return None

    def _atomic_transition(self, operation, *args, **kwargs):
        active_before = set(self._active_records())
        recorded_before = set(self.answers)
        checkpoint = (dict(self.context), dict(self.category_answers), deepcopy(self.answers),
                      dict(self.variables), dict(self.attestations),
                      dict(self.attestation_basis), deepcopy(self.history),
                      self.focus_category, self.revision)
        try:
            update = operation(*args, **kwargs)
            active_after = set(self._active_records())
            # Only report retained answers whose applicability changed. Do not
            # treat newly entered or deliberately removed answers as restored.
            retained = recorded_before & self.answers.keys()
            update["restored_answers"] = sorted(retained & (active_after - active_before))
            update["suspended_answers"] = sorted(retained & (active_before - active_after))
            return update
        except Exception:
            (self.context, self.category_answers, self.answers, self.variables, self.attestations,
             self.attestation_basis, self.history,
             self.focus_category, self.revision) = checkpoint
            raise

    def revise_context(self, context: Mapping):
        """Replace the entire draft scope and reconsider scope-specific wording."""
        return self._atomic_transition(self._revise_context, self._checked_context(context))

    def _revise_context(self, context):
        before = self.analyze()["risks"]
        cleared = []
        if context != self.context:
            # Identical field names can have different contracts in different
            # scopes. Retain requested decisions and parameters, never silently
            # reuse a completed text field or a declaration about another work.
            cleared = sorted([f"variable:{key}" for key in self.variables]
                             + [f"attestation:{key}" for key in self.attestations])
            self.context = context
            self.variables.clear()
            self.attestations.clear()
            self.attestation_basis.clear()
            self.revision += 1
            self.history.append({"revision": self.revision, "action": "revise_context",
                                 "context": dict(sorted(context.items()))})
        state = self.state()
        return {"revision": self.revision, "next_question": self.next_question(),
                "cleared_answers": cleared, "state": state,
                "new_notifications": [risk for risk in state["analysis"]["risks"] if risk not in before]}

    @staticmethod
    def _new_notifications(before, after):
        # More choices can depend on the same omitted term. Keep the complete
        # dependency list in the analysis without repeating the same warning.
        ongoing = {risk["id"] for risk in before if risk["id"].startswith("omitted-wording:")}
        return [risk for risk in after if risk["id"] not in ongoing and risk not in before]

    def answer(self, question_id: str, decision, *, parameters: Mapping | None = None,
               basis_sha256: str | None = None):
        """Answer or revise a decision and return new contextual notifications."""
        return self._atomic_transition(self._answer_impl, question_id, decision,
                                       parameters=parameters, basis_sha256=basis_sha256)

    def _validated_choice(self, definition, decision, parameters):
        question_id = definition.id
        _check(isinstance(decision, str), f"decision for {question_id} must be text")
        choice = _normalize(decision)
        _check(choice in definition.options, f"invalid decision for {question_id}: {choice}")
        _check(parameters is None or isinstance(parameters, Mapping),
               f"parameters for {question_id} must be an object")
        supplied = {} if parameters is None else dict(parameters)
        allowed_parameters = set(definition.parameters)
        if choice == "conditional":
            allowed_parameters.add("condition")
        _check(set(supplied) <= allowed_parameters,
               f"unknown parameter for {question_id}")
        _check(all(_parameter_applies(definition.parameters.get(name, {"type": "string"}), choice)
                   for name in supplied),
               f"parameter is not applicable to the {question_id} decision")
        validated = {name: _validate_parameter(value, definition.parameters.get(name, {"type": "string"}),
                                               f"{question_id}.{name}",
                                               trusted_pattern=(self.question_vocabulary_qualification == "selected-sces"
                                                     or (self.question_vocabulary_qualification == "synthetic"
                                                         and self.library.synthetic)))
                     for name, value in supplied.items()}
        return choice, validated

    def _answer_impl(self, question_id: str, decision, *, parameters: Mapping | None = None,
                     basis_sha256: str | None = None):
        _check(isinstance(question_id, str) and bool(question_id),
               "question ID must be a nonempty string")
        _check(basis_sha256 is None or question_id.startswith("attestation:"),
               "basis_sha256 applies only to attestation questions")
        before = self.analyze()["risks"]
        if question_id.startswith("category:"):
            category = question_id.partition(":")[2]
            _check(category in self.categories, f"unknown category: {category}")
            choice = _normalize(decision)
            _check(choice in _CATEGORY_CHOICES, f"invalid category choice: {choice}")
            self.category_answers[category] = choice
            self.focus_category = category if choice == "specify" else None
            stored = {"question": question_id, "decision": choice}
        elif question_id.startswith("parameter:"):
            parts = question_id.split(":", 2)
            _check(len(parts) == 3 and bool(parts[1]) and bool(parts[2]),
                   "parameter question ID must name an attribute and detail")
            _, identifier, name = parts
            _check(identifier in self._active_records(),
                   f"attribute {identifier} is not active")
            rule = self.by_id[identifier].parameters.get(name)
            _check(rule is not None, f"unknown parameter: {name}")
            _check(_parameter_applies(rule, self.answers[identifier]["decision"]),
                   f"parameter {name} is not applicable to the {identifier} decision")
            value = _validate_parameter(decision, rule, question_id,
                                        trusted_pattern=(self.question_vocabulary_qualification == "selected-sces"
                                                         or (self.question_vocabulary_qualification == "synthetic"
                                                             and self.library.synthetic)))
            self.answers[identifier]["parameters"][name] = value
            stored = {"question": question_id, "value": value}
        elif question_id.startswith("condition:"):
            identifier = question_id.partition(":")[2]
            _check(identifier in self._active_records()
                   and self.answers[identifier]["decision"] == "conditional",
                   "condition question is not currently applicable")
            rule = self.by_id[identifier].parameters.get("condition", {"type": "string"})
            _check(_parameter_applies(rule, "conditional"),
                   f"condition is not applicable to the {identifier} decision")
            value = _validate_parameter(decision, rule, question_id,
                                        trusted_pattern=(self.question_vocabulary_qualification == "selected-sces"
                                                         or (self.question_vocabulary_qualification == "synthetic"
                                                             and self.library.synthetic)))
            self.answers[identifier]["parameters"]["condition"] = value
            stored = {"question": question_id, "value": value}
        elif question_id.startswith("variable:"):
            name = question_id.partition(":")[2]
            _check(re.fullmatch(r"[A-Z][A-Z0-9_]*", name) is not None,
                   "invalid license text variable")
            _check(name not in self._parameter_variables,
                   f"{name} is reserved for an attribute parameter")
            _check(isinstance(decision, str) and decision.strip() == decision
                   and bool(decision)
                   and all(char == "\n" or char.isprintable()
                           for char in decision),
                   "license text value must be explicit single-line text or a qualified path list")
            self.library.validate_variable(name, decision, context=self.context,
                                           any_match=True)
            self.variables[name] = decision
            stored = {"question": question_id, "value": decision}
        elif question_id.startswith("attestation:"):
            identifier = question_id.partition(":")[2]
            _check(any(rule["id"] == identifier and rule["kind"] == "require_attestation"
                       for rule in self.library.matching_rules(
                           self._rule_decisions(), context=self.context)),
                   f"attestation {identifier} is not currently applicable")
            choice = _normalize(decision)
            _check(choice in {"confirm", "cannot_confirm"},
                   f"invalid attestation answer: {choice}")
            basis = self._current_attestation_basis(identifier)
            _check(basis_sha256 is None or (isinstance(basis_sha256, str) and basis_sha256 == basis),
                   "attestation basis changed or invalid; review the current draft before answering")
            self.attestations[identifier] = choice
            self.attestation_basis[identifier] = basis
            stored = {"question": question_id, "decision": choice, "basis_sha256": basis}
        else:
            definition = self.by_id.get(question_id)
            _check(definition is not None, f"unknown licensing attribute: {question_id}")
            _check(self.category_answers.get(definition.category) == "specify"
                   and definition.applies(self._effective_decisions(), self.by_id),
                   f"question {question_id} is not currently applicable")
            choice, validated = self._validated_choice(definition, decision, parameters)
            self.answers[question_id] = {"decision": choice, "parameters": validated}
            self.focus_category = definition.category
            stored = {"question": question_id, "decision": choice,
                      "parameters": dict(validated)}
        if not question_id.startswith("attestation:"):
            # Any subsequent change could alter the listed work or package.
            # A previous confirmation cannot silently authorize that change.
            self.attestations.clear()
            self.attestation_basis.clear()
        self.revision += 1
        self.history.append({"revision": self.revision, **stored})
        after = self.analyze()["risks"]
        return {"revision": self.revision, "next_question": self.next_question(),
                "new_notifications": self._new_notifications(before, after),
                "state": self.state()}

    def revise(self, question_id, decision, *, parameters=None, basis_sha256=None):
        return self.answer(question_id, decision, parameters=parameters, basis_sha256=basis_sha256)

    def apply_revisions(self, changes):
        """Apply an ordered set of category and attribute choices as one rollback unit."""
        _check(isinstance(changes, dict) and changes, "provide at least one proposed choice")
        self._require_selected_library()
        return self._atomic_transition(self._apply_revisions_impl, dict(changes))

    def _apply_revisions_impl(self, changes):
        before = self.analyze()["risks"]
        for key, value in changes.items():
            _check(isinstance(key, str) and (key in self.by_id or key.startswith("category:"))
                   and isinstance(value, str), "check accepts only attribute and category choices")
            update = self._answer_impl(key, value)
        update["new_notifications"] = self._new_notifications(before, update["state"]["analysis"]["risks"])
        return update

    def _package_options(self):
        """Map each in-scope profile to exact extra IDs and its ordered wording."""
        available, matched = _available_package_cores(self.library, self.context)
        options = {}
        for rule in matched:
            core = rule["member_clause_ids"]
            options[rule["id"]] = {
                tuple(key for key in sequence if key not in core): tuple(available[key] for key in sequence)
                for sequence in (core, *rule.get("package_extensions", ()))
                if set(sequence) <= available.keys()
            }
        return options

    def package_extensions(self):
        """List exact optional additions in renderer order, independent of draft answers."""
        self._require_selected_library()
        with self.library.composition_guard():
            return [(rule, extras) for rule, choices in sorted(self._package_options().items())
                    for extras in sorted(choices) if extras]

    def extension_choices(self, *, selection=None):
        """Describe optional additions and the next check for this draft."""
        return self._sequence_choices(core=False, selection=selection)

    def package_choices(self, *, selection=None):
        """List complete core choices without changing answers or confirming declarations."""
        return self._sequence_choices(core=True, selection=selection)

    def _sequence_choices(self, *, core, selection=None):
        self._require_selected_library()
        choices = []
        with self.library.composition_guard():
            options = self._package_options()
            if not options or (not core and not any(extras for group in options.values() for extras in group)):
                return choices
            package = self._package_locked()
            rendered = ([c["id"] for c in package["provenance.json"]["clauses"]]
                        if package["LICENSE"] else [])
            for rule, sequences in sorted(options.items()):
                for extras, units in sorted(sequences.items()):
                    if (core and extras) or (not core and not extras):
                        continue
                    decisions = []
                    for unit in units:
                        if not core and unit["id"] not in extras:
                            continue
                        for key, state in unit["expresses"]:
                            definition = self.by_id[key]
                            decisions.append({
                                "clause_id": unit["id"], "attribute": key, "decision": state,
                                "question": definition.question, "label": self._option_labels(definition)[state],
                                "inherent": key in unit["inherent_permissions"],
                                "consequence": self._consequences(definition).get(state)})
                    entry = {"package_rule": rule, "extensions": list(extras), "decisions": decisions}
                    members = [unit["id"] for unit in units]
                    if core:
                        entry["member_clauses"] = members
                    if selection is not None:
                        # The extension display lists only additions. Mandatory
                        # requirements apply to the entire resulting sequence.
                        entry["package_selection_review"] = self._review_package_members(selection, members)
                    if rendered == [unit["id"] for unit in units]:
                        choices.append({**entry, "next_step": {"status": "current"}})
                        continue
                    # Inspect the same sequence the explicit check command will
                    # replay. Reopening a skip still needs a separate opt-in.
                    try:
                        trial = self._preview_units(rule, extras, units, revisit_skips=not core)
                    except GenerationError as error:
                        path = {"status": "review", "reason": str(error)}
                        # An addition may conflict with the current draft even
                        # when an explicit replacement selects the exact target.
                        try:
                            switch = self.preview_package_switch(rule, extensions=extras)
                        except GenerationError:
                            if not rendered and "cannot_confirm" not in self.attestations.values():
                                review = self._package_revision_review(units)
                                if (not review and core and self.history
                                        and self.history[-1].get("action") == "revise_context"):
                                    protected = sorted(k for k, row in self.answers.items()
                                                       if row["parameters"] or row["decision"] in
                                                       {"conditional", "explicit_absence"})
                                    if protected:
                                        path["reason"] += (" Review these retained choices individually in the new "
                                                           "scope before relying on the package: " + ", ".join(protected) + ".")
                                    else:
                                        review = self._scope_revision_review(rule, units)
                                if review:
                                    field = "joint_answer_review" if "answers" in review else "answer_review"
                                    path[field] = review
                                    if review.get("required_confirmations"):
                                        entry["required_confirmations"] = review["required_confirmations"]
                        else:
                            path["switch_preview"] = {key: switch[key] for key in (
                                "previous_package_rule", "previous_extensions", "previous_decisions",
                                "withdrawn_decisions", "removed_expressions", "changes",
                                "cleared_parameters", "cleared_declarations") if key in switch}
                            if switch.get("required_confirmations"):
                                entry["required_confirmations"] = switch["required_confirmations"]
                    else:
                        changes = trial["changes"]
                        skipped = [key for key in changes if (
                            self.category_answers.get(key.removeprefix("category:"))
                            if key.startswith("category:") else self.answers.get(key, {}).get("decision")
                        ) == "no_preference"]
                        path = {"status": "revisit_skips" if skipped else "preview",
                                "reopened": skipped, "changed_questions": list(changes),
                                "cleared_declarations": trial["cleared_declarations"]}
                        if trial.get("required_confirmations"):
                            entry["required_confirmations"] = trial["required_confirmations"]
                    choices.append({**entry, "next_step": path})
            if not core:
                self._explain_extension_gaps(choices)
        return choices

    def _scope_revision_review(self, rule, units):
        """Offer one checked set of changes immediately after a scope replacement."""
        active = self._active_records()
        prior = {key: row["decision"] for key, row in active.items()}
        target = {key: state for unit in units for key, state in unit["expresses"]}
        protected = {"conditional", "explicit_absence"}
        if protected.intersection(target.values()) or "explicit_absence" in self.category_answers.values():
            return None
        withdrawn = {key: "no_preference" for key, state in prior.items()
                     if key not in target and state != "no_preference"}
        # An existing prohibition cannot be dropped as a skip if the new
        # wording grants the use. Require a visible change to permission.
        for unit in units:
            for key in unit["inherent_permissions"]:
                if prior.get(key) == "prohibit" and target.get(key) == "permit":
                    withdrawn[key] = "permit"
        try:
            preview = self._preview_units(rule, (), units, revisit_skips=True,
                                          withdrawals=withdrawn, replacing=prior, replace_core=True,
                                          scope_review=True)
        except GenerationError:
            return None
        if preview["cleared_parameters"] or preview["restored"]:
            return None
        answers = []
        for key, value in preview["changes"].items():
            if key.startswith("category:"):
                category = key.partition(":")[2]
                question = self.category_prompts.get(category, "Specify choices for " + category.replace("_", " ") + "?")
                current = self.category_answers.get(category)
            else:
                question = self.by_id[key].question
                current = prior.get(key)
            answers.append({"attribute": key, "question": question,
                            "current": current or "unanswered", "proposed": value})
        return {"answers": answers, **{k: preview[k] for k in (
            "member_clauses", "cleared_declarations", "suspended", "inactive_changes",
            "required_confirmations") if k in preview}}

    def _package_revision_review(self, units):
        """Replay all explicit mismatches together against the complete ordered package."""
        active = self._active_records()
        target = {}
        for unit in units:
            for key, value in unit["expresses"]:
                if target.setdefault(key, value) != value:
                    return None
        differences = [key for key, row in active.items()
                       if row["decision"] != "no_preference" and row["decision"] != target.get(key)]
        if not differences:
            return None
        changes = {}
        answers = []
        for key in sorted(differences):
            current = active[key]
            state = target.get(key, "no_preference")
            # Never offer a partial fix or erase a condition, omission or supplied detail.
            if (current["parameters"] or current["decision"] in {"explicit_absence", "conditional"}
                    or state in {"explicit_absence", "conditional"} or state not in self.by_id[key].options):
                return None
            changes[key] = state
            answers.append({"attribute": key, "question": self.by_id[key].question,
                            "current": current["decision"], "proposed": state})
        sequence = [unit["id"] for unit in units]
        try:
            preview = self._preview_revisions(changes, expected_sequence=sequence)
        except GenerationError:
            return None
        if any(preview[k] for k in ("suspended", "restored", "inactive_changes", "cleared_parameters")):
            return None
        review = answers[0] if len(answers) == 1 else {"answers": answers}
        return {**review, "member_clauses": sequence, "cleared_declarations": preview["cleared_declarations"],
                **({"required_confirmations": preview["required_confirmations"]}
                   if preview.get("required_confirmations") else {})}

    def _explain_extension_gaps(self, choices):
        """Link only to inspected combinations covering the exact union of labels."""
        active = self._effective_decisions()
        available = {}
        required = {}
        for row in choices:
            rule = row["package_rule"]
            labels = frozenset((d["attribute"], d["decision"]) for d in row["decisions"])
            needed = required.setdefault(rule, set())
            needed.update((key, state) for key, state in labels if active.get(key) == state)
            status = row["next_step"]["status"]
            if status == "current":
                needed.update(labels)
            if status != "review":
                available.setdefault((rule, labels), []).append(row)
        for row in choices:
            step = row["next_step"]
            if step["status"] != "review":
                continue
            rule = row["package_rule"]
            labels = {(d["attribute"], d["decision"]) for d in row["decisions"]}
            missing = required[rule] - labels
            if not missing:
                continue
            step["outside_extension"] = [{"attribute": k, "decision": v} for k, v in sorted(missing)]
            alternatives = available.get((rule, frozenset(labels | missing)), ())
            if alternatives:
                step["combined_options"] = [
                    {"extensions": list(option["extensions"]), "status": option["next_step"]["status"]}
                    for option in alternatives]

    def preview_package_decisions(self, rule_id=None, *, extensions=(), revisit_skips=False):
        """Preview an exact sequence, optionally reopening skips for its additions only."""
        _check(type(revisit_skips) is bool and (not revisit_skips or extensions),
               "Revisiting skipped choices requires an extension.")
        self._require_selected_library()
        with self.library.composition_guard():
            profiles = self._package_options()
            _check(profiles, "No complete package profile is available in this scope.")
            if rule_id is None and len(profiles) == 1:
                rule_id = next(iter(profiles))
            _check(rule_id in profiles, "Choose one package profile: " + ", ".join(sorted(profiles)))
            _check(isinstance(extensions, (tuple, list)) and all(isinstance(k, str) for k in extensions)
                   and tuple(extensions) in profiles[rule_id],
                   "Choose an exact in-scope extension from the extensions list.")
            units = profiles[rule_id][tuple(extensions)]
        return self._preview_units(rule_id, extensions, units, revisit_skips=revisit_skips)

    def preview_package_switch(self, rule_id, *, extensions=()):
        """Preview a change of core or replacement of optional wording."""
        self._require_selected_library()
        with self.library.composition_guard():
            _check(isinstance(rule_id, str), "Choose a package rule ID.")
            profiles = self._package_options()
            options = profiles.get(rule_id, {})
            _check(isinstance(extensions, (tuple, list)) and all(isinstance(k, str) for k in extensions)
                   and tuple(extensions) in options, "Choose an exact in-scope package sequence.")
            decisions = {row["attribute"]: row["decision"] for row in self.specification()["decisions"]}
            plan = self.library._compose_locked(**self._composition_inputs(decisions), plan_only=True)
            current = next((extras for extras, units in options.items()
                            if [unit["id"] for unit in units] == plan.get("planned_ids")), None)
            if current is None:
                origins = [(rule, units) for rule, variants in profiles.items() for units in variants.values()
                           if [unit["id"] for unit in units] == plan.get("planned_ids")]
                _check(len(origins) == 1, "Select one exact package first.")
                origin, previous = origins[0]
                return self._preview_core_switch(origin, previous, rule_id, options[tuple(extensions)],
                                                 decisions, extensions)
            _check(current, "First select a package with optional wording under this rule.")
            target = options[tuple(extensions)]
            retained = {key for unit in target for key, _ in unit["expresses"]}
            incoming = {key: state for unit in target if unit["id"] in extensions
                        for key, state in unit["expresses"] if key not in unit["inherent_permissions"]}
            core_keys = {key for unit in options[()] for key, _ in unit["expresses"]}
            replacements = {}
            withdrawals = {}
            for unit in options[current]:
                if unit["id"] not in current:
                    continue
                for key, state in unit["expresses"]:
                    if key in core_keys or key in unit["inherent_permissions"]:
                        continue
                    if key in retained and incoming.get(key, state) == state:
                        continue
                    _check(decisions.get(key) == state and key in self.answers,
                           f"Review the existing answer for {key} first.")
                    if key in retained:
                        replacements[key] = state
                    else:
                        withdrawals[key] = "no_preference"
            _check(withdrawals or replacements, "No optional decisions to replace. Use a regular extension preview.")
            preview = self._preview_units(rule_id, extensions, target, revisit_skips=True,
                                          withdrawals=withdrawals, replacing=replacements or None)
            return {**preview, "previous_extensions": list(current),
                    **({"previous_decisions": replacements} if replacements else {}),
                    "withdrawn_decisions": {key: decisions[key] for key in withdrawals}}

    def _preview_core_switch(self, origin, previous, rule_id, units, decisions, extensions):
        """Only replace explicit choices explained by the current exact sequence."""
        prior = {k: state for unit in previous for k, state in unit["expresses"]}
        target = {k for unit in units for k, _ in unit["expresses"]}
        dropped = sorted(prior.keys() - target)
        withdrawals = {key: "no_preference" for key in dropped if key in decisions}
        _check(all(decisions[k] == prior[k] and k in self.answers for k in withdrawals),
               "Review the current terms before replacing the core package.")
        preview = self._preview_units(rule_id, extensions, units, revisit_skips=True,
                                      withdrawals=withdrawals, replacing=prior, replace_core=True)
        return {**preview, "previous_package_rule": origin,
                "replacement_templates": {unit["id"]: unit["text"] for unit in units},
                "previous_member_clauses": [unit["id"] for unit in previous],
                "previous_decisions": {k: decisions[k] for k in preview["changes"] if k in decisions},
                "removed_expressions": {k: prior[k] for k in dropped}}

    def _preview_units(self, rule_id, extensions, units, *, revisit_skips, withdrawals=None, replacing=None,
                       replace_core=False, scope_review=False):
        required = {}
        inherent = set()
        for unit in units:
            for key, state in unit["expresses"]:
                if key in unit["inherent_permissions"]:
                    inherent.add(key)
                    continue
                _check(required.setdefault(key, state) == state,
                       f"Package choices disagree about {key}. Review the individual questions.")
        additions = {key for unit in units if unit["id"] in extensions
                     for key, _ in unit["expresses"] if key not in unit["inherent_permissions"]}
        core = {key for unit in units if unit["id"] not in extensions for key, _ in unit["expresses"]}
        reopen = additions - core if revisit_skips else set()
        if replace_core:
            reopen = set(required)
        changes = dict(withdrawals or {})
        skipped = set()
        blocked_categories = {}
        blocked_answers = []
        for key, state in sorted(required.items()):
            category = self.by_id[key].category
            prior = self.category_answers.get(category)
            if prior is None or (key in reopen and prior == "no_preference"):
                changes["category:" + category] = "specify"
            elif prior != "specify":
                blocked_categories[category] = None
            if key in self.answers:
                decision = self.answers[key]["decision"]
                if replacing and decision == replacing.get(key) and decision != state:
                    changes[key] = state
                elif key in reopen and decision == "no_preference" and decision != state:
                    skipped.add(key)
                elif decision != state:
                    blocked_answers.append(key)
        included = [key for key in sorted(inherent)
                    if self.category_answers.get(self.by_id[key].category) == "explicit_absence"
                    or (self.answers.get(key, {}).get("decision", "no_preference") not in {"permit", "no_preference"}
                        and not (scope_review and changes.get(key) == "permit"))]
        conflicts = []
        if blocked_categories:
            noun = "choice" if len(blocked_categories) == 1 else "choices"
            conflicts.append(f"Review your existing category {noun} for {', '.join(blocked_categories)} first.")
        if blocked_answers:
            noun = "answer" if len(blocked_answers) == 1 else "answers"
            conflicts.append(f"Review your existing {noun} for {', '.join(blocked_answers)} first.")
        if included:
            conflicts.append(f"The grant includes {', '.join(included)}. Review your existing choices first.")
        _check(not conflicts, " ".join(conflicts))
        states = self._effective_decisions()
        _check(not (required.keys() & self.answers.keys()) - states.keys() - skipped,
               "Review inactive package answers before previewing this package.")
        states.update({k: v for k, v in changes.items() if k in self.by_id})
        pending = {k: v for k, v in required.items() if k not in self.answers or k in skipped}
        while pending:
            ready = sorted(k for k in pending if self.by_id[k].applies(states, self.by_id))
            _check(ready, "Review prerequisites for " + ", ".join(sorted(pending)) + " first.")
            for key in ready:
                states[key] = changes[key] = pending.pop(key)
        _check(changes, "The required package choices are already recorded.")
        sequence = [unit["id"] for unit in units]
        preview = self._preview_revisions(changes, expected_sequence=sequence, inherent=inherent)
        if scope_review:
            # Never set aside an instruction implicitly. The check command lists
            # each withdrawal and any skipped answers that become inactive.
            _check(all(changes.get(k, self.answers.get(k, {}).get("decision")) == "no_preference"
                       for k in preview["inactive_changes"] + preview["suspended"]),
                   "Review dependent instructions before changing scope.")
        else:
            _check(not preview["inactive_changes"] and not preview["suspended"],
                   "Review the dependent choices individually before using this package.")
        if revisit_skips:
            _check(not set(preview["restored"]) - skipped,
                   "Review inactive answers before reopening these skipped choices.")
        # A bundled decision can bypass the individual question. Keep this
        # prompt local to the preview, without adding a new confirmation.
        covered = {key for item in preview.get("required_confirmations", ())
                   for key in item["question_ids"]}
        reviews = {
            "warranty_disclaimer": "which promises about the software the offeror intends to exclude",
            "liability_limit": "which losses the recipient might have to bear",
        }
        pending = [key for key in reviews if changes.get(key) == "require" and key not in covered]
        if pending:
            preview["risks"].append({
                "id": "package-risk-allocation", "kind": "risk", "question_ids": pending,
                "qualification": "procedural-uncertainty",
                "message": "Check " + " and ".join(reviews[key] for key in pending)
                           + ". Review the exact wording and applicable law before relying on these terms.",
            })
        # A decision label alone omits the actors, exceptions and limits in the core.
        # Core replacements already carry the entire sequence in replacement_templates.
        if (not replace_core and not scope_review
                and (self.knowledge_qualification == "selected-sces" or self.library.synthetic)):
            preview["core_templates"] = {unit["id"]: unit["text"] for unit in units
                                         if unit["id"] not in extensions}
        return {**preview, "package_rule": rule_id, "member_clauses": sequence,
                **({"extension_templates": {unit["id"]: unit["text"] for unit in units
                                            if unit["id"] in extensions}} if extensions else {}),
                "included_permissions": sorted(inherent)}

    def preview_linked_decisions(self):
        """Try the current wording dependencies without committing any answers."""
        question = self.next_question() or {}
        linked = question.get("linked_decisions", ())
        _check(question.get("kind") in {"unsupported", "resolution"} and linked,
               "The current question has no linked wording choices to preview.")
        required = {}
        categories = set()
        for item in linked:
            key, value = item["attribute"], item["decision"]
            _check(required.setdefault(key, value) == value,
                   f"Linked choices disagree about {key}. Review the alternatives separately.")
            category = self.by_id[key].category
            if self.category_answers.get(category) != "specify":
                categories.add(category)
        changes = {"category:" + category: "specify" for category in sorted(categories)}
        # Preserve existing answers with parameters when opening a skipped
        # category. Only change the decisions needed by this exact wording.
        for definition in self.definitions:
            key = definition.id
            if key in required and self.answers.get(key, {}).get("decision") != required[key]:
                changes[key] = required[key]
        _check(changes, "The linked choices are already recorded. Review the remaining issues.")
        preview = self.preview_revisions(changes)
        if question["kind"] == "resolution":
            _check((preview["next_question"] or {}).get("id") != question["id"],
                   "The proposed wording leaves this conflict unresolved.")
        _check(not preview["inactive_changes"],
               "Review the prerequisite questions before applying these linked choices.")
        return preview

    def _revision_trial(self, changes):
        """Replay proposed choices in order without transferring declarations or writing a draft."""
        self._require_selected_library()
        trial = GenerationSession.from_checkpoint(
            self._snapshot or self.definitions, self.library, self.checkpoint(),
            knowledge_revision=self.knowledge_revision, allow_synthetic=self.library.synthetic,
            question_vocabulary_qualification=(None if self._snapshot is not None
                                               else self.question_vocabulary_qualification),
            category_prompts=self.category_prompts)
        update = trial.apply_revisions(changes)
        return trial, update

    def compare_revisions(self, changes, candidate_id, *, selection=None):
        """Compare proposed answers with one edition without applying them to this draft."""
        trial, _ = self._revision_trial(changes)
        return {**trial.compare_profile(candidate_id, selection=selection), "hypothetical": True}

    def preview_revisions(self, changes):
        """Report the effects of proposed choices on a separate session."""
        return self._preview_revisions(changes)

    def _preview_revisions(self, changes, *, expected_sequence=None, inherent=()):
        before = set(self._active_records())
        trial, update = self._revision_trial(changes)
        if expected_sequence is not None:
            decisions = {row["attribute"]: row["decision"] for row in trial.specification()["decisions"]}
            inputs = trial._composition_inputs(decisions)
            # A linked grant can cover a still-unanswered use. Test the skip
            # path only in the planner, leaving the actual question open.
            for key in inherent:
                inputs["decisions"].setdefault(key, "no_preference")
            # Required parameters will be collected after the preview. Their
            # slots must be present, but never supply speculative values.
            parameters = list(trial._pending_parameters())
            pending = {f"{key}_{name}".upper() for key, name, _ in parameters}
            # Free-form conditions are separate questions, outside the
            # vocabulary's parameter list. Reserve their slots here only.
            with_parameters = {key for key, _, _ in parameters}
            pending.update(f"{key}_CONDITION".upper() for key in trial._pending_conditions()
                           if key not in with_parameters)
            inputs["required_variables"].update(pending)
            inputs["unavailable_variables"] -= pending
            with trial.library.composition_guard():
                plan = trial.library._compose_locked(**inputs, plan_only=True)
            _check(plan.get("planned_ids") == expected_sequence,
                   "The proposed answers do not select this exact package sequence. "
                   "Review existing choices or select a matching combination from extensions.")
        after = set(trial._active_records())
        retained = self.answers.keys() & trial.answers.keys()
        analysis = update["state"]["analysis"]
        if expected_sequence is not None:
            conflicts = [issue["message"] for issue in analysis["issues"]
                         if issue["kind"] == "contradiction"]
            _check(not conflicts, "Conflicting package choices. " + " ".join(conflicts))
        confirmations = [issue for issue in analysis["issues"] if issue["kind"] == "missing-attestation"]
        # Use the exact planned sequence, even while unanswered questions
        # prevent rendering. Never record an implied use as a user choice.
        effects = (trial.library.permission_disclosures(expected_sequence, trial.specification())
                   if expected_sequence and inherent else [])
        return {"changes": dict(changes), "next_question": update["next_question"],
                **({"permission_effects": effects} if effects else {}),
                **({"required_confirmations": confirmations} if confirmations else {}),
                "suspended": sorted(retained & (before - after)),
                "restored": sorted(retained & (after - before)),
                "inactive_changes": sorted((changes.keys() & self.by_id.keys()) - after),
                "cleared_parameters": sorted(key for key in changes if key in self.answers
                                             and self.answers[key]["parameters"]
                                             and self.answers[key] != trial.answers.get(key)),
                "cleared_declarations": sorted(self.attestations),
                "risks": analysis["risks"]}

    def remove(self, question_id):
        """Withdraw a recorded decision or detail, including inactive children."""
        return self._atomic_transition(self._remove_impl, question_id)

    def _remove_impl(self, question_id):
        _check(isinstance(question_id, str) and bool(question_id),
               "question ID must be a nonempty string")
        if question_id.startswith("category:"):
            category = question_id.partition(":")[2]
            _check(category in self.category_answers,
                   f"no recorded answer for {question_id}")
            target = self.category_answers
            key = category
        elif question_id.startswith(("parameter:", "condition:")):
            if question_id.startswith("parameter:"):
                parts = question_id.split(":", 2)
                _check(len(parts) == 3 and bool(parts[1]) and bool(parts[2]),
                       "parameter question ID must name an attribute and detail")
                _, identifier, name = parts
            else:
                identifier, name = question_id.partition(":")[2], "condition"
            record = self.answers.get(identifier)
            _check(record is not None and name in record["parameters"],
                   f"no recorded answer for {question_id}")
            target = record["parameters"]
            key = name
        elif question_id.startswith("variable:"):
            name = question_id.partition(":")[2]
            _check(name in self.variables, f"no recorded answer for {question_id}")
            target = self.variables
            key = name
        elif question_id.startswith("attestation:"):
            identifier = question_id.partition(":")[2]
            _check(identifier in self.attestations,
                   f"no recorded answer for {question_id}")
            target = self.attestations
            key = identifier
        else:
            _check(question_id in self.answers, f"no recorded answer for {question_id}")
            target = self.answers
            key = question_id
        before = self.analyze()["risks"]
        del target[key]
        if not question_id.startswith("attestation:"):
            self.attestations.clear()
            self.attestation_basis.clear()
        else:
            self.attestation_basis.pop(key, None)
        if question_id.startswith("category:") and self.focus_category == key:
            self.focus_category = None
        self.revision += 1
        self.history.append({"revision": self.revision, "question": question_id,
                             "action": "remove"})
        after = self.analyze()["risks"]
        return {"revision": self.revision, "next_question": self.next_question(),
                "new_notifications": self._new_notifications(before, after),
                "state": self.state()}

    def _comparison_snapshot(self):
        self._require_selected_library()
        _check(self._snapshot is not None, "draft comparisons require a knowledge snapshot")
        _check(self._snapshot.revision == self.knowledge_revision
               and self._snapshot.qualification == self.knowledge_qualification,
               "comparison knowledge differs from the draft")
        return self._snapshot

    @contextmanager
    def _comparison_package(self):
        """Bind a read to one draft revision, including an unfinished specification."""
        revision = self.revision
        yield self.package()
        _check(self.revision == revision,
               "draft changed during comparison. Compare the current draft again.")

    def review_selection(self, selection: SelectionSession):
        """Compare active Choose intentions with this draft without importing answers."""
        with self._comparison_package() as package:
            return self._review_selection(selection, package)

    @staticmethod
    def _comparison_fields(package):
        # Session variables can survive revisions that remove their clause.
        # Only the delivered specification identifies fields used in LICENSE.
        if package["LICENSE"] is None or "rendered_fields" not in package["license.json"]:
            return {}
        return {"rendered_fields": deepcopy(package["license.json"]["rendered_fields"])}

    @staticmethod
    def _rendered_effects(package):
        if package["LICENSE"] is None:
            return []
        return [risk for risk in package["review.json"]["risks"] if risk["id"].startswith("grant-effect:")]

    def _rendered_expressions(self, package):
        """Index emitted clauses by exact attribute and decision in document order."""
        links = {}
        if package["LICENSE"] is not None:
            for item in package["provenance.json"]["clauses"]:
                identifier = item["id"]
                for key, state in self.library.clauses[identifier]["expresses"]:
                    links.setdefault((key, state), []).append(identifier)
        return links

    def _selection_snapshot(self, selection):
        snapshot = self._comparison_snapshot()
        _check(isinstance(selection, SelectionSession) and selection.snapshot is snapshot,
               "restore Choose answers against the same knowledge snapshot as the draft")
        return snapshot

    def _selection_inputs(self, selection):
        return self._selection_snapshot(selection), selection.to_dict()

    @staticmethod
    def _selection_evidence(selection, answer):
        """Keep prior edition-specific decisions separate from proposed or rendered terms."""
        key = answer["attribute_id"]
        wording = {}
        prior = answer.get("applicability_confirmation")
        terms = prior if isinstance(prior, list) else [prior] if prior else []
        rejected = [row for row in terms if row.get("reject_grant")]
        if rejected:
            wording["rejected_grants"] = deepcopy(rejected)
            wording["rejected_grant_evidence"] = selection.rejected_grant_evidence(key)
        confirmations = [row for row in terms if row.get("confirmed")]
        if confirmations:
            wording["applicability_confirmations"] = deepcopy(confirmations)
            wording["opposing_term_evidence"] = selection.opposing_term_evidence(key)
        return wording

    def review_package_selection(self, selection, preview):
        """Inspect an exact package preview before applying changes or confirming terms."""
        self._require_selected_library()
        _check(isinstance(preview, Mapping), "Expected a package preview.")
        members = preview.get("member_clauses")
        _check(isinstance(members, (list, tuple)) and members and all(isinstance(k, str) for k in members),
               "Expected an ordered clause list in the package preview.")
        members = tuple(members)
        with self.library.composition_guard():
            # A saved preview can outlive its scope or reuse authorization.
            # Separate extensions must never be reviewed as a single offer.
            if any(rule["kind"] == "package_profile" for rule in self.library.rules):
                available = any(
                    members == tuple(unit["id"] for unit in units)
                    for rule, options in self._package_options().items()
                    if preview.get("package_rule", rule) == rule
                    for units in options.values())
            else:
                # Standalone wording libraries have no package planner.
                available = ("package_rule" not in preview and len(members) == 1
                             and any(unit["id"] == members[0]
                                     for unit in self.library._applicable_wordings(self.context)))
            _check(available, "The package preview does not match a current in-scope sequence.")
            return self._review_package_members(selection, members)

    def _review_package_members(self, selection, members):
        snapshot, saved = self._selection_inputs(selection)
        rows = self._package_request_rows(saved, members, mandatory_only=False)
        preferences = []
        answers = {a["attribute_id"]: a for a in saved["answers"]}
        for row in rows:
            answer = answers[row["attribute_id"]]
            row.update(self._selection_evidence(selection, answer))
            if answer["strength"] == "preference":
                preferences.append(row)
        return {"knowledge_revision": snapshot.revision, "hypothetical": True,
                "mandatory": [r for r in rows if answers[r["attribute_id"]]["strength"] == "mandatory"],
                **({"preferences": preferences} if preferences else {}),
                "note": "Proposed package decisions only. Check scope, conditions and wording before applying. "
                        "Labels alone cannot establish legal compatibility."}

    def package_coverage(self, selection):
        """Check joint coverage across exact sequences, never unions of separate options."""
        self._require_selected_library()
        _, saved = self._selection_inputs(selection)
        missing = {a["attribute_id"] for a in saved["answers"]
                   if a["strength"] == "mandatory" and a["state"] != "no_preference"}
        required = len(missing)
        count = 0
        linked = []
        confirmations = {}
        with self.library.composition_guard():
            for rule, sequences in sorted(self._package_options().items()):
                for extras, units in sorted(sequences.items()):
                    count += 1
                    rows = self._package_request_rows(saved, [unit["id"] for unit in units], mandatory_only=True)
                    missing.difference_update(row["attribute_id"] for row in rows if row["sources"])
                    if rows and all(row["sources"] for row in rows):
                        # Inspect only the decisions the package itself would ask for.
                        # Inherent permissions are links, not questionnaire answers.
                        choices = {}
                        for unit in units:
                            for key, state in unit["expresses"]:
                                if key not in unit["inherent_permissions"]:
                                    choices.setdefault(key, set()).add(state)
                        decisions = {k: next(iter(values)) for k, values in choices.items()
                                     if len(values) == 1}
                        checks = []
                        for item in self.library.matching_rules(decisions, context=self.context):
                            if item["kind"] != "require_attestation":
                                continue
                            checks.append(item["id"])
                            confirmations[item["id"]] = {k: item[k] for k in
                                                         ("message", "question_ids", "qualification")}
                        conditional = [{key: row[key] for key in ("attribute_id", "requested", "sources")}
                                       for row in rows if row["status"] == "check_conditions"]
                        linked.append({"package_rule": rule, "extensions": list(extras),
                                       **({"conditional_decisions": conditional} if conditional else {}),
                                       **({"confirmation_ids": sorted(checks)} if checks else {}),
                                       **{status: [r["attribute_id"] for r in rows if r["status"] == status]
                                          for status in ("different_label", "check_conditions")}})
        return {"mandatory_count": required, "sequences_checked": count, "unlinked_in_scope": sorted(missing),
                "jointly_linked": linked,
                **({"confirmation_previews": confirmations} if confirmations else {}),
                "note": "Checks mandatory decision links across cores and extensions in this scope. "
                        "Review each sequence for conflicts, conditions and actual wording before use."}

    def _package_request_rows(self, saved, members, *, mandatory_only):
        indexed = {}
        for identifier in members:
            unit = self.library.clauses[identifier]
            for key, state in unit["expresses"]:
                indexed.setdefault(key, []).append({
                    "clause_id": identifier, "decision": state,
                    "included_permission": key in unit["inherent_permissions"]})
        rows = []
        for answer in saved["answers"]:
            if answer["state"] == "no_preference" or (mandatory_only and answer["strength"] != "mandatory"):
                continue
            key, requested = answer["attribute_id"], answer["state"]
            sources = indexed.get(key, [])
            states = {item["decision"] for item in sources}
            if not states:
                status = "no_linked_decision"
            elif "conditional" in states or requested == "conditional" or answer["conditions"]:
                status = "check_conditions"
            elif states != {requested}:
                status = "different_label"
            elif answer["context"] or answer["context_actions"]:
                status = "check_conditions"
            else:
                status = "same_label"
            rows.append({"attribute_id": key, "requested": requested, "status": status,
                         "conditions": answer["conditions"], "context": answer["context"],
                         "context_actions": answer["context_actions"], "sources": sources})
        return sorted(rows, key=lambda item: item["attribute_id"])

    def _require_current_package(self, package):
        """A comparison can outlive the rendering it started from."""
        with self.library.composition_guard():
            self._require_selected_library()
            if package["LICENSE"] is not None:
                _check(all(self.library._reuse_current(self.library.clauses[row["id"]])
                           for row in package["provenance.json"]["clauses"]),
                       "bounded wording-risk decision expired or withdrawn during draft review")

    def _review_selection(self, selection, package):
        snapshot, saved = self._selection_inputs(selection)
        spec = package["license.json"]
        draft = {row["attribute"]: row for row in _draft_comparison_choices(spec, snapshot.definitions)}
        effects = self._rendered_effects(package)
        expressions = self._rendered_expressions(package)
        permission_clauses = {}
        for effect in effects:
            key = effect["attribute"]
            ids = [item["id"] for item in package["provenance.json"]["clauses"]
                   if key in self.library.clauses[item["id"]]["inherent_permissions"]]
            _check(ids, "rendered permission has no supporting clause")
            permission_clauses[key] = ids
        linked = set()
        rows = []
        for answer in saved["answers"]:
            if answer["state"] == "no_preference":
                continue
            key = answer["attribute_id"]
            definition = self.by_id[key]
            choice = draft.get(key, {})
            decision = choice.get("decision")
            status = ("open" if decision is None else
                      "different_label" if decision != answer["state"] else
                      "same_label")
            wording = self._selection_evidence(selection, answer)
            scoped = bool(answer["context"] or answer["context_actions"])
            direct = expressions.get((key, decision), [])
            if direct:
                wording["decision_clauses"] = direct
                if ("conditional" in (answer["state"], decision) or
                        answer["conditions"] or choice.get("parameters") or
                        (scoped and decision == answer["state"])):
                    wording["check_decision_conditions"] = True
                linked.update(direct)
            grants = [effect for effect in effects if effect["attribute"] == key]
            if grants:
                ids = permission_clauses[key]
                linked.update(ids)
                wording.update({
                    "rendered_permission": "permit", "rendered_clauses": ids,
                    "grant_effects": deepcopy(grants),
                    "permission_review": ("same_label" if answer["state"] == "permit" and not scoped else
                                          "review_conditions" if answer["state"] in {"conditional", "permit"} else
                                          "different_label")})
            rows.append({"attribute_id": key, "category": definition.category,
                         "question": definition.question, "strength": answer["strength"],
                         "requested": answer["state"], "conditions": answer["conditions"],
                         "context": answer["context"], "context_actions": answer["context_actions"],
                         "draft_decision": decision, "draft_parameters": choice.get("parameters", {}),
                         "omitted_category": choice.get("omitted_category"), "status": status, **wording})
        rows.sort(key=lambda row: (row["strength"] != "mandatory", row["attribute_id"]))
        # Inspect the reverse direction as well. A clause may grant rights
        # outside every substantive Choose answer, even for a skipped category.
        requested = {r["attribute_id"] for r in rows}
        prior_states = {a["attribute_id"]: "inactive" for a in saved["inactive_answers"]}
        prior_states.update({a["attribute_id"]: "no_preference" for a in saved["answers"]
                             if a["state"] == "no_preference"})
        additions = []
        if package["LICENSE"] is not None:
            for key in sorted((draft.keys() | permission_clauses.keys()) - requested):
                choice = draft.get(key, {})
                decision = choice.get("decision")
                direct = expressions.get((key, decision), [])
                grants = permission_clauses.get(key, [])
                if not direct and not grants:
                    continue  # Omission or intent alone is not rendered wording.
                linked.update(direct)
                linked.update(grants)
                additions.append({
                    "attribute_id": key, "choose_status": prior_states.get(key, "unanswered"),
                    "draft_decision": decision, "draft_parameters": deepcopy(choice.get("parameters", {})),
                    **({"decision_clauses": direct} if direct else {}),
                    **({"rendered_permission": "permit", "rendered_clauses": grants,
                        "grant_effects": [deepcopy(e) for e in effects if e["attribute"] == key]} if grants else {}),
                })
        # Index only the evidence available for each mandatory request.
        # Even a directly linked decision still needs scope and wording review.
        mandatory = {}
        for row in rows:
            if row["strength"] != "mandatory":
                continue
            if package["LICENSE"] is None:
                reason = "text_withheld"
            elif row.get("permission_review") == "review_conditions":
                reason = "check_grant_conditions"
            elif row.get("permission_review") == "different_label":
                reason = "different_grant"
            elif row["draft_decision"] == "explicit_absence":
                reason = "intentional_omission"
            elif not (row.get("decision_clauses") or row.get("rendered_clauses")):
                reason = "no_linked_wording"
            elif row.get("check_decision_conditions"):
                reason = "check_decision_conditions"
            elif row["status"] == "different_label":
                reason = "different_decision"
            else:
                reason = "inspect_wording"
            mandatory.setdefault(reason, []).append(row["attribute_id"])
        # Keep the evidence index stable. Flag opposing instructions separately,
        # including omissions selected for an entire category.
        opposites = [{"attribute_id": row["attribute_id"], "requested": row["requested"],
                      "draft_decision": row["draft_decision"]} for row in rows
                     if package["LICENSE"] is not None and row["strength"] == "mandatory"
                     and {row["requested"], row["draft_decision"]} == {"require", "explicit_absence"}]
        result = {"knowledge_revision": snapshot.revision, "decisions": rows,
                  **self._comparison_fields(package),
                  "mandatory_review": mandatory,
                  **({"opposing_omissions": opposites} if opposites else {}),
                  "draft_confirmations": self._draft_confirmations(package),
                  "additional_terms": additions,
                  "draft_context": spec["context"], "draft_status": package["status"],
                  "license_sha256": package["provenance.json"]["license_sha256"],
                  "draft_evidence": ([unit for unit in self._draft_evidence(package) if unit["id"] in linked]
                                     if linked else []),
                  "inactive_answers": [a["attribute_id"] for a in saved["inactive_answers"]],
                  "note": "Choose answers are reminders only. Review the draft scope, conditions and "
                          "wording separately. Matching labels do not establish that a requirement is met."}
        self._require_current_package(package)
        return result

    def comparison_candidates(self):
        """Find editions for inspection without changing answers or claiming equivalence."""
        with self._comparison_package() as package:
            return self._comparison_candidates(package)

    def _comparison_candidates(self, package):
        return self._find_terms(None, package)

    def comparison_gaps(self):
        """Report label coverage and any combination that needs separate inspection."""
        with self._comparison_package() as package:
            return self._comparison_gaps(package)

    def _comparison_gaps(self, package):
        snapshot = self._comparison_snapshot()
        choices = _draft_comparison_choices(package["license.json"], snapshot.definitions)
        if not choices:
            return None
        extra = _additional_permissions(self._rendered_effects(package), {r["attribute"] for r in choices})
        result = {**_draft_search_gaps(snapshot, choices), **_search_disclosures(extra, ())}
        self._require_current_package(package)
        return result

    def find_terms(self, attributes):
        """Limit inspection to named choices without relaxing the draft itself."""
        with self._comparison_package() as package:
            return self._find_terms(attributes, package)

    def _find_terms(self, attributes, package):
        result = _draft_comparison_candidates(self._comparison_snapshot(), package["license.json"],
                                              attributes=attributes, effects=self._rendered_effects(package))
        self._require_current_package(package)
        return result

    def compare_profile(self, candidate_id, *, selection=None):
        """Compare the current specification to one exact edition, even before completion."""
        with self._comparison_package() as package:
            return self._compare_package(candidate_id, package, selection=selection)

    def _draft_evidence(self, package):
        """Locate each already emitted unit in LICENSE without splitting on internal paragraphs."""
        if package["LICENSE"] is None:
            return []
        provenance = package["provenance.json"]
        raw = package["LICENSE"].encode("utf-8")
        _check(sha256(raw).hexdigest() == provenance["license_sha256"], "draft digest mismatch")
        evidence = []
        start = 0
        for row in provenance["clauses"]:
            clause = self.library.clauses[row["id"]]
            text = _render_clause_text(clause, provenance["applied_variables"])
            content = text.encode("utf-8")
            end = start + len(content)
            _check(raw[start:end] == content and sha256(content).hexdigest() == row["rendered_sha256"],
                   "rendered clause differs from draft evidence")
            evidence.append({**{key: deepcopy(row[key]) for key in
                                ("id", "version", "rendered_sha256", "qualifications")},
                             "license_utf8_range": {"start": start, "end": end},
                             "rendered_text": text})
            separator = b"\n" if len(evidence) == len(provenance["clauses"]) else b"\n\n"
            _check(raw.startswith(separator, end), "draft clause separator mismatch")
            start = end + len(separator)
        _check(start == len(raw), "draft contains unbound text")
        return evidence

    def _draft_confirmations(self, package):
        # A broad decision can require a narrower delivery or scope choice.
        # Keep author confirmations separate from the edition's evidence.
        confirmations = []
        if package["LICENSE"] is not None:
            rules = {rule["id"]: rule for rule in self.library.matching_rules(
                self._rule_decisions(), context=self.context) if rule["kind"] == "require_attestation"}
            answers = package["license.json"].get("attestations", ())
            _check([item["rule_id"] for item in answers] == sorted(rules),
                   "The draft confirmations differ from the active rules.")
            for answer in answers:
                key = answer["rule_id"]
                rule = rules.get(key)
                _check(answer["answer"] == self._attestation_answer(key) == "confirm"
                       and answer.get("basis_sha256") == self.attestation_basis[key],
                       "The draft confirmation does not match the current answers.")
                confirmations.append({
                    "rule_id": key, "question_ids": list(rule["question_ids"]),
                    "message": rule["message"], "basis_sha256": answer["basis_sha256"],
                    "rule_sha256": rule["rule_sha256"], "qualification": _plain(rule["qualification"])})
        return confirmations

    def _compare_package(self, candidate_id, package, *, selection=None):
        snapshot = self._comparison_snapshot()
        chooser = SelectionSession(snapshot)
        profile = chooser.inspect_profile(candidate_id)
        candidate = next(item for item in snapshot.candidates if item.id == candidate_id)
        report = _compare_generation_profile(package["license.json"], profile, snapshot.definitions)
        report.update(chooser._related_network_offer(profile))
        rendered = package["LICENSE"] is not None
        provenance = package["provenance.json"]
        report.update(draft_status=package["status"], license_sha256=provenance["license_sha256"],
                      comparison_basis="rendered_specification" if rendered else "intent_only")
        report["draft_evidence"] = self._draft_evidence(package)
        report.update(self._comparison_fields(package))
        checks = [{"identifier": row["identifier"], "qualification": _plain(row["qualification"]),
                   "differences": differences}
                  for row, differences in self._alternative_checks(
                      package["license.json"], provenance["license_sha256"],
                      provenance["applied_variables"], candidate_id)]
        report["existing_license_check"] = {
            "status": ("intent_only" if not rendered else "no_mapping" if not checks else
                       "exact_match" if any(not item["differences"] for item in checks) else "no_exact_match"),
            "synthetic": self.library.synthetic, "checks": checks}
        report["draft_confirmations"] = self._draft_confirmations(package)
        expressions = self._rendered_expressions(package)
        report["effect_limit"] = (
            "The comparison tests your choices against existing terms. It does not establish "
            "the legal effect of the draft or whether it can replace the existing license.")
        choices = {}
        for row in report["decisions"]:
            key, state = row["attribute_id"], row["draft_decision"]
            condition = row["draft_parameters"].get("condition")
            choices[key] = SelectionAnswer(key, state, "mandatory",
                                           (condition,) if isinstance(condition, str) and condition else (),
                                           direction=_question_direction(self.by_id[key]))
        active = chooser._active_answers(choices)
        report["inherent_effects"] = self._rendered_effects(package)
        # A grant can cover a use even when the author skipped its question.
        # Keep these evaluations out of user intent and question activation.
        extra = _additional_permissions(report["inherent_effects"], choices)
        report["additional_permissions"] = [
            {**cell, "rendered_permission": "permit", "effect_ids": extra[cell["attribute_id"]]}
            for cell in profile["cells"] if cell["attribute_id"] in extra]
        _check(len(report["additional_permissions"]) == len(extra),
               "rendered permission lacks a comparison attribute")
        # An edition may impose conditions the author never asked about.
        # Keep the whole cell (including conflicting or unresolved siblings).
        # No answer, omission, or conclusion about draft wording follows.
        report["other_edition_terms"] = []
        report["other_edition_observations"] = []
        if rendered:
            for cell in profile["cells"]:
                key = cell["attribute_id"]
                if key in choices or key in extra:
                    continue
                substantive = any(fact["state"] in {"permit", "require", "prohibit", "conditional"}
                                  for fact in cell["facts"])
                bucket = "other_edition_terms" if substantive else "other_edition_observations"
                entry = {**cell, "comparison": "unassessed_draft_effect"}
                matches = _draft_wording_locations(report["draft_evidence"], self.library.clauses, key)
                if matches:
                    entry["draft_wording_matches"] = matches
                report[bucket].append(entry)
        for row in [*report["decisions"], *report["additional_permissions"]]:
            key = row["attribute_id"]
            answer = (choices[key] if key in choices else
                      SelectionAnswer(key, row["rendered_permission"], "mandatory", direction="grant"))
            state = answer.state
            evaluation = _evaluate_one(candidate, answer, include_evidence=False)
            row["comparison"] = evaluation["outcome"]
            row["explanation"] = evaluation["reason"]
            # Retain the general label comparison for discovery. Evaluate
            # the exact draft separately, without confirming any prerequisites.
            context = report["draft_context"]
            # Generation context accepts free text, unlike the exact scope
            # choices in Choose. Unequal labels need not be disjoint.
            unmatched = _unmatched_draft_dimensions(candidate.facts.get(key, ()), context)
            row["unmatched_draft_dimensions"] = unmatched
            if unmatched:
                scoped = {"outcome": "unknown",
                          "reason": "Check the recorded scope against the draft for "
                                    + ", ".join(unmatched) + ". Different labels may overlap."}
            else:
                scoped = (_evaluate_one(candidate, replace(answer, context=context), include_evidence=False)
                          if context else evaluation)
            row["draft_scope_comparison"] = scoped["outcome"]
            row["draft_scope_explanation"] = scoped["reason"]
            # Keep Choose's warnings tied to the evaluation that produced them.
            # A general conflict warning cannot establish overlap in draft scope.
            for flag in ("possible_conflict", "grant_evidence_gap", "restriction_evidence_gap"):
                if flag in evaluation:
                    row[flag] = evaluation[flag]
                if flag in scoped:
                    row["draft_scope_" + flag] = scoped[flag]
            # Start from the requested decision alone. This answers a
            # separate question about the existing license, never a
            # translation or confirmation of free-form draft scope.
            row["edition_scope_previews"] = []
            row["edition_conditional_terms"] = []
            if scoped["outcome"] in {"unknown", "conditional"}:
                row["edition_scope_previews"] = [
                    option for option in chooser._scope_previews(candidate, answer)
                    if option["details"] != context]
                if key in active and not row["draft_parameters"]:
                    for option in chooser._conditional_revisions(candidate, answer, active, answers=choices):
                        action = option["action"]
                        row["edition_conditional_terms"].append({
                            "claim": option["claim"], "direction": answer.direction,
                            "conditions": action["conditions"], "context": action["context"]})
            row["rendered_clauses"] = expressions.get((key, state), [])
        if selection is not None:
            self._selection_snapshot(selection)
            # Evaluate the existing edition independently of the draft. Keep
            # requests even when the draft has no corresponding decision.
            report["choose_evaluations"] = [
                {"answer": answer.to_dict(), **_evaluate_one(candidate, answer)}
                for answer in selection._active_answers().values()
                if answer.state != "no_preference"]
        self._require_current_package(package)
        return report

    def checkpoint(self):
        """Save current inputs, including suspended choices, without prior attestations."""
        return {"kind": "generation-session-v1",
                "knowledge_revision": self.knowledge_revision,
                "knowledge_qualification": self.knowledge_qualification,
                "catalog_revision": self.library.knowledge_revision,
                "question_vocabulary_qualification": self.question_vocabulary_qualification,
                "context": dict(self.context), "category_answers": dict(self.category_answers),
                "focus_category": self.focus_category, "answers": deepcopy(self.answers),
                "variables": dict(self.variables)}

    @classmethod
    def from_checkpoint(cls, definitions, library, saved, **options):
        """Revalidate untrusted draft inputs against the caller's own knowledge and library."""
        _check(isinstance(saved, dict) and isinstance(saved.get("context"), dict),
               "invalid generation session")
        session = cls(definitions, library, context=saved["context"], **options)
        template = session.checkpoint()
        _check(saved.keys() == template.keys(), "unexpected or missing generation session fields")
        for key in ("kind", "knowledge_revision", "knowledge_qualification", "catalog_revision",
                    "question_vocabulary_qualification"):
            _check(saved[key] == template[key], f"generation session differs in {key}")
        for key in ("category_answers", "answers", "variables"):
            _check(isinstance(saved[key], dict) and all(isinstance(k, str) for k in saved[key]),
                   f"invalid generation session {key}")
        for key, value in saved["category_answers"].items():
            _check(key in session.categories and isinstance(value, str) and value in _CATEGORY_CHOICES,
                   "invalid saved category answer")
            session.category_answers[key] = value
        # An inactive answer must survive a parent revision, but cannot
        # contribute to composition unless the normal activation rules allow it.
        for key, record in saved["answers"].items():
            _check(key in session.by_id and isinstance(record, dict)
                   and record.keys() == {"decision", "parameters"}
                   and isinstance(record["parameters"], dict), "invalid saved generation answer")
            choice, values = session._validated_choice(
                session.by_id[key], record["decision"], record["parameters"])
            session.answers[key] = {"decision": choice, "parameters": values}
        focus = saved["focus_category"]
        _check(focus is None or (isinstance(focus, str) and session.category_answers.get(focus) == "specify"),
               "invalid saved category focus")
        session.focus_category = focus
        for name, value in saved["variables"].items():
            session.answer("variable:" + name, value)
        session.history.clear()
        session.revision = 0
        return session

    def state(self):
        return {"revision": self.revision, "knowledge_revision": self.knowledge_revision,
                "context": dict(sorted(self.context.items())),
                "attestations": {key: answer for key in sorted(self.attestations)
                                 if (answer := self._attestation_answer(key)) is not None},
                "category_answers": dict(sorted(self.category_answers.items())),
                "answers": {key: {"decision": value["decision"],
                                  "parameters": dict(value["parameters"])}
                            for key, value in sorted(self.answers.items())},
                "variables": dict(sorted(self.variables.items())),
                "next_question": self.next_question_summary(),
                "analysis": self.analyze()}

    def answer_status(self):
        """Report recorded choices separately from the operative specification."""
        active = self._active_records()
        return {
            "active": {key: active[key]["decision"] for key in sorted(active)},
            "suspended": sorted(self.answers.keys() - active.keys()),
            "unanswered": sorted(self.by_id.keys() - self.answers.keys()),
        }

    def next_question_summary(self):
        # This method intentionally avoids calling next_question recursively from state().
        pending = [category for category in self.categories
                   if category not in self.category_answers]
        return {"pending_categories": pending, "answered_attributes": len(self._active_records())}

    def preview_archive(self):
        """Return a preview and optional ready ZIP digest from the same composition."""
        with self.library.composition_guard():
            package = self.package()
            if package["status"] != "ready":
                return package, None
            data, _ = self._archive_from_package_locked(package)
            return package, sha256(data).hexdigest()

    def _package_files(self, package, *, allow_synthetic=False):
        # Serialize only a freshly validated draft, never a caller's mutable
        # preview. A matching LICENSE alone cannot bind the confirmation basis,
        # review, summary or rule provenance to this session.
        current = self._package_locked()
        permitted = {"ready"} | ({"synthetic-test-only"} if allow_synthetic else set())
        _check(current["status"] in permitted, "package is incomplete or unsupported")
        # Python equality alone can conflate JSON booleans and numbers.
        _check(package == current and encode(package) == encode(current),
               "package differs from trusted composition or current review")
        package = current
        files = {
            "LICENSE": package["LICENSE"].encode("utf-8"),
            "license.json": encode(package["license.json"]),
            "summary.txt": package["summary.txt"].encode("utf-8"),
            "provenance.json": encode(package["provenance.json"]),
            "review.json": encode(package["review.json"]),
        }
        clause_ids = tuple(row["id"] for row in package["provenance.json"]["clauses"])
        return files, clause_ids

    def package_archive(self, *, allow_synthetic=False):
        """Return reproducible ZIP bytes containing the complete package."""
        with self.library.composition_guard():
            data, _ = self._package_archive_locked(allow_synthetic=allow_synthetic)
            return data

    def _package_archive_locked(self, *, allow_synthetic=False, expected_package=None):
        # Bind the report to this write. _package_files recomposes under the
        # guard and serializes only the trusted result, never the caller's copy.
        preview = self.package() if expected_package is None else expected_package
        return self._archive_from_package_locked(preview, allow_synthetic=allow_synthetic)

    def _archive_from_package_locked(self, package, *, allow_synthetic=False):
        files, clause_ids = self._package_files(package, allow_synthetic=allow_synthetic)
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            for name, content in files.items():
                info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, content, compress_type=ZIP_STORED)
        self._require_selected_library()
        _check(all(self.library._reuse_current(self.library.clauses[identifier])
                   for identifier in clause_ids),
               "bounded wording-risk decision expired during package construction")
        return buffer.getvalue(), clause_ids

    def install_archive(self, output: Path, *, force=False, dry_run=False,
                        allow_synthetic=False, source_root: Path | None = None,
                        expected_sha256: str | None = None, expected_package: dict | None = None):
        """Publish the whole package as one protected atomic file write."""
        with self.library.composition_guard():
            return self._install_archive_locked(
                output, force=force, dry_run=dry_run,
                allow_synthetic=allow_synthetic, source_root=source_root,
                expected_sha256=expected_sha256, expected_package=expected_package)

    def _install_archive_locked(self, output: Path, *, force=False, dry_run=False,
                                allow_synthetic=False, source_root: Path | None = None,
                                expected_sha256: str | None = None, expected_package: dict | None = None):
        from license_index.distribution import validate_build_destination
        from license_index.records import ROOT
        reviewed_revision = self.revision
        data, clause_ids = self._package_archive_locked(
            allow_synthetic=allow_synthetic, expected_package=expected_package)
        digest = sha256(data).hexdigest()
        if expected_sha256 is not None:
            _check(isinstance(expected_sha256, str) and expected_sha256 == digest,
                   "archive differs from the reviewed SHA-256 digest. Preview the current package again.")
        output = Path(output)
        _check(output.suffix.lower() == ".zip", "package archive needs a .zip target")
        validate_build_destination(Path(source_root) if source_root is not None else ROOT,
                                   output)

        def check_authority(_stat_output):
            # The composition guard serializes withdrawals, but time still
            # advances while the destination is checked and the ZIP staged.
            self._require_selected_library()
            _check(all(self.library._reuse_current(self.library.clauses[identifier])
                       for identifier in clause_ids),
                   "bounded wording-risk decision expired before package installation")
            _check(self.revision == reviewed_revision,
                   "draft changed during installation. Preview the current package again.")

        check_authority(output.lstat)
        preserved = write_license(output, data, force=force, dry_run=dry_run,
                                  before_publish=check_authority)
        return {"output": str(output), "dry_run": dry_run,
                "written": not dry_run, "sha256": digest,
                "preserved_output": str(preserved) if preserved else None}

    def install_package(self, directory: Path, *, force=False, dry_run=False,
                        allow_synthetic=False):
        """Refuse directory publication; the complete ZIP is the atomic route."""
        raise GenerationError(
            "directory package publication cannot bind verified files to the renamed "
            "source on every supported filesystem; use install_archive or --write "
            "--output PACKAGE.zip")
