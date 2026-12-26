"""Adaptive Choose sessions, revisions, challenges and ranking explanations."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace as dataclass_replace
from collections import Counter
from typing import Mapping

from license_index.licensing_framework import (
    KnowledgeSnapshot, DEFAULT_DECISION_LABELS,
)
from license_index.records import require


from license_index.criteria import (
    STRENGTHS,
    SelectionAnswer as SelectionAnswer,
    _CONTEXT_ORDER,
    _CONTEXT_QUESTIONS,
    _EVIDENCE_FIELDS,
    _NEGATIVE_PREDICATES,
    _NUMBERED_PERIOD,
    _OUTCOMES,
    _applicability_actions as _applicability_actions,
    _condition_signature as _condition_signature,
    _confirmable_conflict as _confirmable_conflict,
    _confirmed_scope,
    _confirmed_terms,
    _context_comparisons as _context_comparisons,
    _edition_words as _edition_words,
    _evaluate_one as _evaluate_one,
    _evidence_score as _evidence_score,
    _exact_negative_term,
    _express_grant as _express_grant,
    _fact_outcome as _fact_outcome,
    _focus_context as _focus_context,
    _grant_or_restriction,
    _isolated_findings,
    _mandatory_gap as _mandatory_gap,
    _match_score as _match_score,
    _matching_descriptions as _matching_descriptions,
    _opposing_terms as _opposing_terms,
    _plain_context as _plain_context,
    _question_direction as _question_direction,
    _rejected_grant,
    _requested_term as _requested_term,
    _required_context as _required_context,
    comparison_class as comparison_class,
)


from license_index.assessment import Assessment


class SelectionSession(Assessment):
    """Mutable interview, previews, revisions and session replay."""

    def __init__(self, snapshot: KnowledgeSnapshot):
        super().__init__(snapshot)
        # Prompt order is local to the interview, never a saved scope decision.
        self.topics_first = False
        self.context_skips: set[tuple[str, str]] = set()
        self.history: list[dict] = []
        self._score_snapshot = snapshot
        self._score_population = ()
        self._direct_scores = {}
        self._leader_answers = {}
        self._leader_ids = set()
        self._leader_scores = {}

    def checkpoint(self):
        """Save only user inputs, including suspended choices and scope skips."""
        return {"selection_session": "1.0.0",
                "knowledge_revision": self.snapshot.revision,
                "source_commit": self.snapshot.source_commit,
                **self._saved_inputs()}

    def _saved_inputs(self):
        active = self._active_answers()
        return {"answers": [answer.to_dict() for answer in active.values()],
                "inactive_answers": [answer.to_dict() for key, answer in self.answers.items()
                                     if key not in active],
                "applicability_skips": [
                    {"attribute_id": attribute, "dimension": dimension}
                    for attribute, dimension in sorted(self.context_skips)]}

    @classmethod
    def from_checkpoint(cls, snapshot, saved):
        require(isinstance(saved, dict) and saved.get("selection_session") == "1.0.0",
                "expected a Choose session saved with --save-session")
        return cls.from_saved(snapshot, saved)

    @classmethod
    def from_saved(cls, snapshot: KnowledgeSnapshot, saved: Mapping):
        """Restore active and inactive decisions from a validated saved result."""
        require(isinstance(saved, dict) and saved.get("knowledge_revision") == snapshot.revision,
                "saved selection knowledge revision differs from the current snapshot")
        if "selection_session" in saved:
            require(saved["selection_session"] == "1.0.0"
                    and saved.keys() == {"selection_session", "knowledge_revision", "source_commit",
                                         "answers", "inactive_answers", "applicability_skips"}
                    and saved["source_commit"] == snapshot.source_commit,
                    "invalid Choose session or mismatched source commit")
        active = saved.get("answers")
        inactive = saved.get("inactive_answers", [])
        skips = saved.get("applicability_skips", [])
        require(isinstance(active, list) and isinstance(inactive, list)
                and isinstance(skips, list), "invalid saved selection state")
        session = cls(snapshot)
        saved_fields = {"attribute_id", "state", "strength", "conditions",
                        "context", "context_actions"}
        for row in (*active, *inactive):
            require(isinstance(row, dict)
                    and set(row) in (saved_fields,
                                     saved_fields | {"applicability_confirmation"}),
                    "invalid saved selection answer")
            identifier = row["attribute_id"]
            require(isinstance(identifier, str) and identifier in session.definitions
                    and identifier not in session.answers,
                    "duplicate or unknown saved selection answer")
            # Existing answers are revocable even while their prerequisite is
            # inactive. The placeholder permits the ordinary answer validator
            # to check every saved field without inventing a temporary choice.
            session.answers[identifier] = SelectionAnswer(identifier, "no_preference")
            session.answer(identifier, row["state"], strength=row["strength"],
                           conditions=row["conditions"], context=row["context"],
                           context_actions=row["context_actions"],
                           applicability_confirmation=row.get("applicability_confirmation"))
        for item in skips:
            require(isinstance(item, dict)
                    and set(item) == {"attribute_id", "dimension"},
                    "invalid saved applicability skip")
            identifier, dimension = item["attribute_id"], item["dimension"]
            require(isinstance(identifier, str) and identifier in session.answers
                    and session.answers[identifier].state != "no_preference"
                    and isinstance(dimension, str) and dimension
                    and dimension not in session.answers[identifier].context
                    and dimension not in session.answers[identifier].context_actions
                    and any(dimension in _required_context(fact, (dimension,))
                            for candidate in snapshot.candidates
                            for fact in candidate.facts.get(identifier, ())),
                    "saved applicability skip does not match an answered scope")
            session.context_skips.add((identifier, dimension))
        current = session.progress()
        normalized_active = [{**row, "applicability_confirmation":
                              row.get("applicability_confirmation")} for row in active]
        normalized_inactive = [{**row, "applicability_confirmation":
                                row.get("applicability_confirmation")} for row in inactive]
        require(current["answers"] == normalized_active
                and current["inactive_answers"] == normalized_inactive
                and current["applicability_skips"] == skips,
                "saved selection activation or applicability differs from current knowledge")
        session.history.clear()
        return session

    def answer(self, attribute_id: str, state: str, *, strength: str = "preference",
               conditions=(), context=None, context_actions=None,
               applicability_confirmation=None):
        require(attribute_id in self.definitions, f"unknown attribute: {attribute_id}")
        definition = self.definitions[attribute_id]
        require(state in definition.options, f"invalid answer for {attribute_id}: {state}")
        require(strength in STRENGTHS, f"invalid requirement strength: {strength}")
        require(attribute_id in self.answers
                or definition.applies({key: answer.state for key, answer in self._active_answers().items()},
                                      self.definitions),
                f"question is not active: {attribute_id}")
        require(isinstance(conditions, (list, tuple))
                and all(isinstance(item, str) and item.strip() for item in conditions),
                "answer conditions must be nonempty strings")
        if conditions and state in _NEGATIVE_PREDICATES:
            require(any(_exact_negative_term(fact, state, conditions)
                        for candidate in self.snapshot.candidates
                        if candidate.kind == "license" and candidate.state == "active"
                        for fact in candidate.facts.get(attribute_id, ())),
                    "choose the exact recorded conditions for this prohibition or absence")
        else:
            require(state == "conditional" or not conditions,
                    "answer conditions require a conditional decision")
        context = {} if context is None else context
        require(isinstance(context, dict) and all(isinstance(key, str) and isinstance(value, str)
                                                  for key, value in context.items()),
                "invalid answer context")
        context_actions = {} if context_actions is None else context_actions
        require(isinstance(context_actions, dict), "invalid applicability actions")
        normalized_actions = {}
        for key, value in context_actions.items():
            require(isinstance(key, str) and key and key not in context,
                    "invalid applicability actions")
            # Legacy saved `other` lacks the choices shown to the user. It is
            # retained as uncertainty, never proof of inapplicability.
            rejected = () if value == "other" else value
            require(isinstance(rejected, (list, tuple))
                    and all(isinstance(item, str) and item for item in rejected),
                    "invalid applicability actions")
            normalized_actions[key] = tuple(sorted(set(rejected)))
        multiple = isinstance(applicability_confirmation, list)
        confirmations = (applicability_confirmation if multiple else
                         [] if applicability_confirmation is None else [applicability_confirmation])
        require(not multiple or bool(confirmations), "empty applicability confirmation list")
        checked = []
        seen_claims = set()
        if confirmations:
            require(self.snapshot.qualification != "archive-observation",
                    f"Cannot replay the confirmation for {attribute_id} from unverified archive observations. "
                    "Use the matching qualified checkout with --policy to replay the original answers, "
                    "or start a separate interview without confirmations.")
            requested = _requested_term(state, _question_direction(definition))
            fields = {"claim", "conditions", "context", "confirmed"}
            if state == "conditional" or conditions:
                require(requested is not None and conditions,
                        "conditional confirmation needs a directed question and explicit conditions")
                fields.add("overlap")
            express = _express_grant(attribute_id, state)
            eligible_facts = [
                fact
                for candidate in self.snapshot.candidates
                if candidate.kind == "license" and candidate.state == "active"
                for fact in candidate.facts.get(attribute_id, ())
                if fact.qualification in {"selected-sces", "synthetic"}
                and (_confirmable_conflict(fact, requested, express=express)
                     or (requested == "permit" and _question_direction(definition) == "grant"
                         and _confirmable_conflict(fact, "prohibit")))]
            eligible_claims = {(fact.claim["id"], fact.claim["revision"]) for fact in eligible_facts
                               if _confirmable_conflict(fact, requested, express=express)}
        for confirmation in confirmations:
            limited_grant = requested == "permit" and _question_direction(definition) == "grant"
            reject = (((state == "prohibit" and not conditions) or limited_grant) and isinstance(confirmation, dict)
                      and confirmation.get("reject_grant") is True)
            rejected_fields = (fields - {"confirmed", "overlap"}) | {"reject_grant"}
            if limited_grant:
                rejected_fields.add("requested_conditions")
            require(requested in {"permit", "require", "prohibit", "explicit_absence"} and strength == "mandatory"
                    and isinstance(confirmation, dict)
                    and ((reject and confirmation.keys() == rejected_fields)
                         or (confirmation.keys() == fields and confirmation["confirmed"] is True)),
                    "applicability confirmation requires a mandatory permission, duty, prohibition or omission")
            if reject and limited_grant:
                require(confirmation["requested_conditions"] == list(conditions),
                        "grant rejection does not match the requested conditions")
            elif conditions:
                require(confirmation["overlap"] == {"state": requested, "conditions": list(conditions)},
                        "confirmation does not cover the requested conditions")
            claim = confirmation["claim"]
            checked_conditions = confirmation["conditions"]
            checked_context = confirmation["context"]
            require(isinstance(claim, dict) and claim.keys() == {"kind", "id", "revision"}
                    and claim["kind"] == "claim" and isinstance(claim["id"], str)
                    and type(claim["revision"]) is int and claim["revision"] > 0
                    and isinstance(checked_conditions, list) and checked_conditions
                    and all(isinstance(item, str) and item.strip() for item in checked_conditions)
                    and len(set(checked_conditions)) == len(checked_conditions)
                    and isinstance(checked_context, dict)
                    and all(isinstance(key, str) and key and isinstance(value, str) and value
                            for key, value in checked_context.items()),
                    "invalid applicability confirmation")
            identity = (claim["id"], claim["revision"])
            require(identity in eligible_claims or (reject and limited_grant),
                    "applicability confirmation does not identify a confirmable conflict")
            if reject:
                trial = SelectionAnswer(attribute_id, state, strength, conditions=tuple(conditions),
                                        direction=_question_direction(definition), context=context,
                                        context_actions=normalized_actions,
                                        applicability_confirmation=confirmation)
                require(any(_rejected_grant(fact, trial) for fact in eligible_facts),
                        "rejected grant must match the recorded scope, conditions and answer context")
            require(identity not in seen_claims, "duplicate applicability confirmation")
            seen_claims.add(identity)
            checked.append({"claim": dict(claim), "conditions": list(checked_conditions),
                            "context": dict(checked_context), ("reject_grant" if reject else "confirmed"): True})
            if reject and limited_grant:
                checked[-1]["requested_conditions"] = list(conditions)
            elif conditions:
                checked[-1]["overlap"] = deepcopy(confirmation["overlap"])
        applicability_confirmation = checked if multiple else (checked[0] if checked else None)
        previous = self.answers.get(attribute_id)
        self.answers[attribute_id] = SelectionAnswer(
            attribute_id, state, strength, tuple(conditions), dict(context),
            normalized_actions, _question_direction(definition), applicability_confirmation
        )
        active_ids = set(self._active_answers())
        for key, prior in tuple(self.answers.items()):
            if key not in active_ids and prior.applicability_confirmation is not None:
                self.answers[key] = dataclass_replace(prior, applicability_confirmation=None)
        if state == "no_preference":
            self.context_skips = {item for item in self.context_skips if item[0] != attribute_id}
        else:
            self.context_skips = {item for item in self.context_skips
                                  if item[0] != attribute_id
                                  or item[1] not in context and item[1] not in context_actions}
        progress = self.progress()
        self.history.append({
            "action": "revise" if previous else "answer", "attribute_id": attribute_id,
            "candidate_count": progress["candidate_count"],
        })
        return progress

    def revise(self, attribute_id: str, state: str, **kwargs):
        require(attribute_id in self.answers, f"no earlier answer for {attribute_id}")
        previous = self.answers[attribute_id]
        kwargs.setdefault("strength", previous.strength)
        kwargs.setdefault("conditions", previous.conditions if state == previous.state else ())
        kwargs.setdefault("context", dict(previous.context))
        kwargs.setdefault("context_actions", {
            key: value for key, value in previous.context_actions.items()
            if key not in kwargs["context"]})
        kwargs.setdefault("applicability_confirmation", None)
        return self.answer(attribute_id, state, **kwargs)

    def remove(self, attribute_id: str):
        require(attribute_id in self.answers, f"no earlier answer for {attribute_id}")
        del self.answers[attribute_id]
        self.context_skips = {item for item in self.context_skips if item[0] != attribute_id}
        progress = self.progress()
        self.history.append({"action": "remove", "attribute_id": attribute_id,
                             "candidate_count": progress["candidate_count"]})
        return progress

    def _context_values(self, attribute_id: str, *, ignore_context=False,
                        revising_dimension=None, excluded_ids=None, collect_sources=None,
                        collect_scopes=None) -> dict[str, set[str]]:
        """Qualified scope values in candidates not excluded by other answers."""
        active = self._active_answers()
        require(not (ignore_context and revising_dimension is not None),
                "invalid applicability revision probe")
        if excluded_ids is not None:
            # Only current answers have scored tiers. Revision menus withdraw
            # an answer and must recompute eligibility with that change.
            require(not ignore_context and revising_dimension is None,
                    "revision requires a fresh eligibility check")
        if excluded_ids is None:
            # Withdraw only this question for revision. Other mandatory
            # outcomes are already keyed by the exact answer and snapshot.
            revising = ignore_context or revising_dimension is not None
            mandatory = {key: answer for key, answer in active.items()
                         if not (revising and key == attribute_id)
                         and answer.strength == "mandatory" and answer.state != "no_preference"}
            population = (c for c in self.snapshot.candidates
                          if c.kind == "license" and c.state == "active")
            columns = self._progress_outcomes(mandatory, tuple(population)) if mandatory else {}
            excluded_ids = {identifier for column in columns.values()
                            for identifier, result in column.items() if result["outcome"] == "conflict"}
        answer = active[attribute_id]
        legacy_dimensions = tuple(
            key for key in ("representation", "index-lifecycle-decision")
            if (ignore_context or revising_dimension == key)
            and (key in answer.context or key in answer.context_actions
                 or (attribute_id, key) in self.context_skips))
        if revising_dimension is not None:
            # Withdraw only this dimension for the revision probe. Other
            # selected material/activity scopes continue to bound the menu.
            answer = SelectionAnswer(
                answer.attribute_id, answer.state, answer.strength,
                answer.conditions,
                {key: value for key, value in answer.context.items()
                 if key != revising_dimension},
                {key: value for key, value in answer.context_actions.items()
                 if key != revising_dimension}, answer.direction)
        current = answer.context
        values: dict[str, set[str]] = {}
        for candidate in self.snapshot.candidates:
            facts = candidate.facts.get(attribute_id)
            if not facts or candidate.kind != "license" or candidate.state != "active":
                continue
            if candidate.id in excluded_ids:
                continue
            for fact in facts:
                if fact.state in {"unresolved", "not_addressed"}:
                    continue
                # Scoped absence can be the only finding that names a
                # dimension needed to resolve a competing grant.
                if not ignore_context and _fact_outcome(fact, answer) == "inapplicable":
                    continue
                required = _required_context(fact, legacy_dimensions)
                if not ignore_context and any(
                        key in current and current[key] != value
                        for key, value in required.items()):
                    continue
                if not ignore_context and any(
                        key in answer.context_actions and value in answer.context_actions[key]
                        for key, value in required.items()):
                    continue
                if collect_scopes is not None and required:
                    collect_scopes.add(tuple(sorted(required.items())))
                for dimension, value in required.items():
                    if (not ignore_context and dimension != revising_dimension
                            and (attribute_id, dimension) in self.context_skips):
                        continue
                    values.setdefault(dimension, set()).add(value)
                    if collect_sources is not None:
                        collect_sources.setdefault((dimension, value), {})[candidate.id] = candidate
        return values

    def scope_sources(self, attribute_id, dimension):
        """Identify editions behind current applicability options without changing intent."""
        active = self._active_answers()
        require(attribute_id in active and active[attribute_id].state != "no_preference",
                "scope lookup requires an active substantive answer")
        sources = {}
        self._context_values(attribute_id, collect_sources=sources)
        return {value: [{"id": row.id, "name": row.name, "edition": row.edition,
                         "identifiers": list(row.identifiers)}
                        for row in sorted(rows.values(), key=lambda row: (row.name, row.id))]
                for (key, value), rows in sorted(sources.items()) if key == dimension}

    def _condition_trial(self, attribute_id, conditions, scope):
        prior = self.answers.get(attribute_id)
        return SelectionAnswer(attribute_id, "conditional", conditions=tuple(conditions),
                               direction=_question_direction(self.definitions[attribute_id]),
                               context={**dict(scope), **(prior.context if prior else {})},
                               context_actions=prior.context_actions if prior else {})

    def inspect_condition(self, candidate_id, attribute_id, conditions, scope):
        """Explain one hypothetical menu choice without recording an answer."""
        self.snapshot.require_current_selection()
        candidate = next((c for c in self.snapshot.candidates if c.id == candidate_id
                          and c.kind == "license" and c.state == "active"), None)
        require(candidate and attribute_id in self.definitions and conditions and any(
            tuple(conditions) == fact.conditions and scope == _required_context(fact)
            and fact.state not in {"not_addressed", "unresolved"}
            for fact in candidate.facts.get(attribute_id, ())), "unknown condition or scope")
        trial = self._condition_trial(attribute_id, conditions, scope)
        require(not (scope.keys() & trial.context_actions.keys()) and all(
            trial.context[k] == v for k, v in scope.items()), "scope differs from the earlier answer")
        return _evaluate_one(candidate, trial)

    def condition_set_details(self, attribute_id: str):
        """Return documented conditions and their exact still-applicable scopes."""
        require(attribute_id in self.definitions, f"unknown attribute: {attribute_id}")
        active = self._active_answers()
        other_mandatory = [answer for key, answer in active.items()
                           if key != attribute_id and answer.strength == "mandatory"
                           and answer.state != "no_preference"]
        prior = active.get(attribute_id)
        context_probe = (SelectionAnswer(
            attribute_id, "conditional", context=prior.context,
            context_actions=prior.context_actions,
            direction=_question_direction(self.definitions[attribute_id]))
            if prior is not None and prior.state != "no_preference" else None)
        options = {}
        for candidate in self.snapshot.candidates:
            if candidate.kind != "license" or candidate.state != "active":
                continue
            if any(_evaluate_one(candidate, answer, include_evidence=False)["outcome"] == "conflict"
                   for answer in other_mandatory):
                continue
            for fact in candidate.facts.get(attribute_id, ()):
                if not fact.conditions or fact.state in {"not_addressed", "unresolved"}:
                    continue
                if context_probe is not None and _fact_outcome(fact, context_probe) == "inapplicable":
                    continue
                conditions = tuple(fact.conditions)
                scope = tuple(sorted(_required_context(fact).items()))
                # The menu may contain restrictions and competing findings.
                # Test the exact displayed choice, including all sibling facts.
                trial = self._condition_trial(attribute_id, conditions, scope)
                supported = (fact.qualification in {"selected-sces", "synthetic"}
                             and trial.direction is not None
                             and not (dict(scope).keys() & trial.context_actions.keys())
                             and _fact_outcome(fact, trial) == "supported"
                             and _evaluate_one(candidate, trial, include_evidence=False)["outcome"] == "supported")
                sources = options.setdefault(conditions, {}).setdefault(scope, [])
                sources.append({"id": candidate.id, "name": candidate.name,
                                "edition": candidate.edition, "identifiers": list(candidate.identifiers),
                                "state": fact.state, "predicate": fact.projection.get("source_predicate"),
                                "supports_scoped_choice": supported, "statement": fact.statement})
        result = []
        for conditions, origins in sorted(options.items()):
            scopes = sorted(origins)
            result.append({"conditions": conditions, "scopes": [dict(scope) for scope in scopes],
                           "sources_by_scope": [sorted(origins[scope], key=lambda row: row["id"])
                                                for scope in scopes]})
        return tuple(result)

    def condition_sets(self, attribute_id: str):
        """Return complete evidence condition tuples still relevant to this answer."""
        return tuple(item["conditions"] for item in self.condition_set_details(attribute_id))

    def condition_texts(self):
        """Only explicit conditions on active answers can be reused as text."""
        return {key: answer.conditions for key, answer in self._active_answers().items()
                if answer.state == "conditional" and answer.conditions}

    def open_topics(self):
        """Unanswered questions that currently accept an explicit no preference."""
        states = {k: v.state for k, v in self._active_answers().items()}
        return [{"id": d.id, "question": d.question} for d in self.snapshot.definitions
                if d.id not in self.answers and "no_preference" in d.options
                and d.applies(states, self.definitions)]

    def skip_topics(self, attributes):
        """Record only the selected no-preference answers, with one rescore."""
        require(isinstance(attributes, list) and attributes
                and all(isinstance(key, str) for key in attributes)
                and len(set(attributes)) == len(attributes),
                "select distinct unanswered topics")
        available = {item["id"] for item in self.open_topics()}
        require(set(attributes) <= available, "select only currently available unanswered topics")
        additions = {key: SelectionAnswer(key, "no_preference",
                                          direction=_question_direction(self.definitions[key]))
                     for key in attributes}
        # Never silently restore a suspended mandatory answer.
        proposed = {**self.answers, **additions}
        require(self._active_answers(proposed).keys() == self._active_answers().keys() | additions.keys(),
                "topic selection changes an existing answer's activation, answer individually")
        self.answers.update(additions)
        progress = self.progress()
        self.history.extend({"action": "answer", "attribute_id": key,
                             "candidate_count": progress["candidate_count"]} for key in attributes)
        return progress

    def skip_scope(self, attribute_id, dimensions):
        """Leave the displayed open dimensions of one requirement uncertain."""
        current = self._next_applicability_question()
        require(current is not None and current["attribute_id"] == attribute_id
                and bool(current.get("skippable_dimensions"))
                and current["skippable_dimensions"] == dimensions,
                "skip scope requires the current list of open dimensions")
        self.context_skips.update((attribute_id, key) for key in dimensions)
        progress = self.progress()
        self.history.append({"action": "skip_scope", "attribute_id": attribute_id,
                             "dimensions": list(dimensions), "candidate_count": progress["candidate_count"]})
        return progress

    def answer_applicability(self, attribute_id: str, dimension: str, value: str):
        """Answer or revise a scope followup without asserting an unknown fact."""
        active = self._active_answers()
        require(attribute_id in active and active[attribute_id].state != "no_preference",
                f"no active substantive answer for {attribute_id}")
        values = self._context_values(attribute_id, ignore_context=True).get(dimension, set())
        require(values, "unknown applicability dimension")
        offered = self._context_values(attribute_id).get(dimension, set())
        # A direct revision has no current prompt. Withdraw this dimension
        # while retaining every other selected scope, then record only the
        # values that would actually be offered in that situation.
        if dimension in active[attribute_id].context or not offered:
            offered = self._context_values(
                attribute_id, revising_dimension=dimension).get(dimension, set())
        actions = _applicability_actions(values)
        # Saved result replay uses null as an explicit skip. Allocate the
        # live token here so even a source value named ':unsure' is safe.
        if value is None:
            value = actions["unsure"]
        legacy_other = value == "other" and value not in values
        if value == "unsure" and value not in values:
            # Preserve the old skip action; an exact 'unsure' fact remains selectable.
            value = actions["unsure"]
        require(legacy_other or value in values or value in actions.values(),
                f"invalid applicability choice for {dimension}: {value}")
        prior = active[attribute_id]
        context = dict(prior.context)
        context_actions = dict(prior.context_actions)
        if value == actions["unsure"]:
            context.pop(dimension, None)
            context_actions.pop(dimension, None)
            self.context_skips.add((attribute_id, dimension))
        elif legacy_other or value == actions["other"]:
            context.pop(dimension, None)
            # Reject only the exact options displayed in this question.
            # Other source scopes may become relevant after an earlier revision.
            context_actions[dimension] = tuple(sorted(
                set(context_actions.get(dimension, ())) | set(offered)))
            self.context_skips.discard((attribute_id, dimension))
        else:
            context[dimension] = value
            context_actions.pop(dimension, None)
            self.context_skips.discard((attribute_id, dimension))
        # Skipping a previously unanswered dimension changes only the menu.
        # A revision of the actual scope still requires fresh confirmation.
        unchanged_skip = (value == actions["unsure"] and context == prior.context
                          and context_actions == prior.context_actions)
        self.answers[attribute_id] = SelectionAnswer(
            attribute_id, prior.state, prior.strength, prior.conditions, context,
            context_actions, prior.direction, prior.applicability_confirmation if unchanged_skip else None)
        progress = self.progress()
        self.history.append({
            "action": "answer_applicability", "attribute_id": attribute_id,
            "dimension": dimension, "value": value,
            "candidate_count": progress["candidate_count"],
        })
        return progress

    def _scope_choices(self, answer, dimension, options, pending, excluded):
        """Group exact findings by option without taking a product of their dimensions."""
        if (len(pending) < 2 or answer.context or answer.context_actions
                or answer.applicability_confirmation or any(
                    key == answer.attribute_id for key, _ in self.context_skips)):
            return {}, {}
        expansions = {}
        for candidate in self.snapshot.candidates:
            if candidate.kind != "license" or candidate.state != "active" or candidate.id in excluded:
                continue
            for fact in candidate.facts.get(answer.attribute_id, ()):
                if fact.state in {"unresolved", "not_addressed"}:
                    continue
                context = _required_context(fact)
                value = context.get(dimension)
                if value not in options or _fact_outcome(fact, answer) == "inapplicable":
                    continue
                expansions.setdefault(value, set()).add(tuple(sorted(context.items())))
        single, alternatives = {}, {}
        for value, contexts in sorted(expansions.items()):
            complete = [dict(items) for items in sorted(contexts) if len(items) > 1]
            if not complete:
                continue
            # Even a narrower scope makes the unsuffixed shortcut ambiguous.
            if len(contexts) == 1:
                single[value] = complete[0]
            else:
                alternatives[value] = complete
        return single, alternatives

    def _pending_scopes(self, records=None):
        self._check_progress_snapshot()
        active = self._active_answers()
        if records is None and any(a.strength == "mandatory" and a.state != "no_preference"
                                   for a in active.values()):
            records = self._candidate_records(include_evidence=False)
        excluded = frozenset(row["id"] for row in records or () if row["tier"] == "excluded")
        for attribute_id, answer in active.items():
            if answer.state == "no_preference":
                continue
            # A skipped dimension is omitted from the menu even if the
            # substantive answer stays unchanged. Revisions compute fresh menus.
            skipped = frozenset(dim for key, dim in self.context_skips if key == attribute_id)
            entry = self._scope_menus.get(attribute_id)
            if entry is None or entry[:3] != (answer, excluded, skipped):
                values = self._context_values(attribute_id, excluded_ids=excluded)
                entry = deepcopy(answer), excluded, skipped, values, None
                self._scope_menus[attribute_id] = entry
            values = entry[3]
            pending = [(dimension, options) for dimension, options in values.items()
                       if dimension not in answer.context
                       and (attribute_id, dimension) not in self.context_skips]
            if not pending:
                continue
            yield attribute_id, answer, pending, excluded

    def scope_checklist(self):
        """List unanswered details without withdrawing any prior rejection."""
        groups = []
        for key, answer, pending, _ in self._pending_scopes():
            dimensions = sorted(dim for dim, _ in pending if dim not in answer.context_actions)
            if dimensions:
                groups.append({"attribute_id": key, "state": answer.state, "strength": answer.strength,
                               "dimensions": dimensions})
        return groups

    def shared_scopes(self):
        """Offer whole recorded contexts for explicit reuse across untouched answers."""
        groups = {}
        for key, answer, _, excluded in self._pending_scopes():
            if (answer.context or answer.context_actions or answer.applicability_confirmation
                    or any(attr == key for attr, _ in self.context_skips)):
                continue
            scopes = set()
            self._context_values(key, excluded_ids=excluded, collect_scopes=scopes)
            for scope in scopes:
                groups.setdefault(scope, []).append(answer)
        return [{"context": dict(scope), "answers": [a.to_dict() for a in answers]}
                for scope, answers in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
                if len(answers) > 1]

    def apply_shared_scope(self, group):
        """Require an exact current offer before applying the user's joint choice."""
        require(group in self.shared_scopes(), "choose a current shared scope and its exact answers")
        # Scope does not change activation. No skips, rejections or confirmations
        # exist on these answers. Re-evaluate the entire population once.
        for item in group["answers"]:
            key = item["attribute_id"]
            self.answers[key] = dataclass_replace(self.answers[key], context=dict(group["context"]))
        progress = self.progress()
        self.history.append({"action": "apply_shared_scope", "group": deepcopy(group),
                             "candidate_count": progress["candidate_count"]})
        return progress

    def leave_scope_uncertain(self, groups):
        current = self.scope_checklist()
        require(current and current == groups, "confirm the current scope checklist")
        for group in current:
            self.context_skips.update((group["attribute_id"], dim) for dim in group["dimensions"])
        progress = self.progress()
        self.history.append({"action": "leave_scope_uncertain", "groups": current,
                             "candidate_count": progress["candidate_count"]})
        return progress

    def _scope_priority(self, item):
        """Estimate a split for this answer without choosing a situation for the user."""
        key, answer, pending, excluded = item
        entry = self._scope_menus[key]
        if entry[4] is not None:
            return entry[4]
        counts = {}
        dimensions = {name for name, _ in pending}
        # A new scope would withdraw an existing confirmation or rejection.
        # Do not use such a revision as a predicted answer.
        if not answer.context_actions and not answer.applicability_confirmation:
            for candidate in self.snapshot.candidates:
                if candidate.kind != "license" or candidate.state != "active" or candidate.id in excluded:
                    continue
                for scope, fact in _isolated_findings(candidate.facts.get(key, ())):
                    context = dict(scope)
                    if (not answer.context.items() <= context.items()
                            or not (context.keys() - answer.context.keys()) <= dimensions
                            or context == answer.context):
                        continue
                    outcome = _fact_outcome(fact, dataclass_replace(answer, context=context))
                    counts.setdefault(scope, Counter())[outcome] += 1
        # Only one whole scope can apply. Preserve answer order on equal scores.
        separation = max((row["conflict"] * (2 * row["supported"] + row["conditional"])
                          / (len(scope) - len(answer.context)) for scope, row in counts.items()), default=0)
        priority = (not bool(answer.applicability_confirmation), bool(separation),
                    answer.strength == "mandatory", separation)
        self._scope_menus[key] = (*entry[:4], priority)
        return priority

    def _next_applicability_question(self, records=None):
        questions = list(self._pending_scopes(records))
        if not questions:
            return None
        attribute_id, answer, pending, excluded = (
            questions[0] if len(questions) == 1 else max(questions, key=self._scope_priority))
        dimension, options = min(
            pending, key=lambda item: (_CONTEXT_ORDER.get(item[0], 2),
                                       len(item[1]), item[0]))
        choices = sorted(options)
        scopes, alternatives = self._scope_choices(answer, dimension, options, pending, excluded)
        actions = _applicability_actions(
            self._context_values(attribute_id, ignore_context=True).get(dimension, options))
        labels = {value: _plain_context(value) for value in choices}
        labels.update({actions["other"]: "A different situation",
                       actions["unsure"]: "I'm not sure"})
        label_counts = Counter(labels.values())
        labels = {value: (f"{label} [exact: {value}]"
                          if label_counts[label] > 1 else label)
                  for value, label in labels.items()}
        # Do not withdraw an earlier rejection of particular values.
        batch = sorted(key for key, _ in pending if key not in answer.context_actions)
        prior = answer.applicability_confirmation
        warning = {}
        if prior:
            warning = {"clears_confirmations": [dict(item["claim"])
                                               for item in (prior if isinstance(prior, list) else [prior])],
                       "preserve_confirmations_option": actions["unsure"]}
        return {
            **warning,
            "id": f"{attribute_id}.context.{dimension}",
            **({"skippable_dimensions": batch} if dimension in batch and len(batch) > 1 else {}),
            "kind": "applicability", "attribute_id": attribute_id,
            "dimension": dimension,
            "question": _CONTEXT_QUESTIONS.get(
                dimension,
                f"Which {_plain_context(dimension)} does your requirement concern?"),
            "options": choices + [actions["other"], actions["unsure"]],
            "option_labels": labels,
            "consequences": {
                actions["other"]: "The listed scoped findings may not apply to your situation.",
                actions["unsure"]: "These findings remain uncertain for your situation.",
            },
            "context_for": self.definitions[attribute_id].question,
            **({"scope_choices": scopes} if scopes else {}),
            **({"scope_alternatives": alternatives} if alternatives else {}),
        }

    def rejected_grant_evidence(self, attribute_id):
        """Resolve rejected offers on the active answer against this exact inventory."""
        return self._decision_evidence(attribute_id, rejected=True)

    def opposing_term_evidence(self, attribute_id):
        """Resolve recorded applicability choices without assuming they excluded an edition."""
        return self._decision_evidence(attribute_id, rejected=False)

    def _decision_evidence(self, attribute_id, *, rejected):
        answer = self._active_answers().get(attribute_id)
        if not answer or not answer.applicability_confirmation:
            return []
        offers = []
        for candidate in self.snapshot.candidates:
            if candidate.kind != "license" or candidate.state != "active":
                continue
            if rejected:
                facts = [fact.to_dict() for fact in candidate.facts.get(attribute_id, ())
                         if _rejected_grant(fact, answer)]
            else:
                facts = [{**fact.to_dict(), "evaluation_outcome": detail["evaluation_outcome"],
                          "matches_confirmation": detail["matches_confirmation"]}
                         for fact, detail in _confirmed_terms(candidate, answer)]
            if facts:
                evaluation = _evaluate_one(candidate, answer, include_evidence=False)
                offers.append({"candidate_id": candidate.id, "name": candidate.name,
                               "edition": candidate.edition, "facts": facts,
                               "outcome": evaluation["outcome"], "reason": evaluation["reason"]})
        return offers

    def inspect_candidates(self):
        return self._candidate_records(include_evidence=True)

    def remaining_ids(self):
        """Check eligibility without constructing every edition's evidence."""
        return {row["id"] for row in self._candidate_records(include_evidence=False)
                if row["tier"] != "excluded"}

    def browse_candidates(self, query="", *, evidence=None, attribute=None):
        """Search the remaining population without narrowing the session or reranking ties."""
        require(isinstance(query, str), "candidate search needs text")
        require(attribute is None or evidence is not None and attribute in self.definitions,
                "choose a known attribute for evidence search")
        if evidence is not None:
            require(isinstance(evidence, str) and evidence.strip(), "enter wording to find in the evidence")
            phrase = " ".join(evidence.split()).casefold()
            candidates = {candidate.id: candidate for candidate in self.snapshot.candidates}
        text = query.strip().casefold()
        records = self._candidate_records(include_evidence=False, summary=True)
        mandatory = {k for k, a in self._active_answers().items()
                     if a.strength == "mandatory" and a.state != "no_preference"}
        progress = self._progress(records)
        ranked = any(progress["tiers"][tier] for tier in ("demonstrated", "conditional", "unresolved"))
        previous = rank = None
        matches = []
        for index, row in enumerate(records, 1):
            if row["tier"] == "excluded":
                continue
            score = _evidence_score(row)
            if ranked and score != previous:
                rank, previous = index, score
            if text and not any(text in field.casefold() for field in
                                (row["name"], row["edition"] or "", row["id"], *row["identifiers"])):
                continue
            evaluations = row.pop("evaluations")
            # Preserve the reason for an evidence gap even when the raw
            # outcome is conditional on a term in the opposite direction.
            if row["mandatory_gap_count"]:
                row["mandatory_gaps"] = {
                    key: (value.get("grant_evidence_gap") or value.get("restriction_evidence_gap")
                          or value.get("duty_evidence_gap") or value["outcome"])
                    for key, value in evaluations.items() if key in mandatory and _mandatory_gap(value)}
            if evidence is not None:
                hits = []
                for key, facts in sorted(candidates[row["id"]].facts.items()):
                    if attribute is not None and key != attribute:
                        continue
                    for fact in facts:
                        fields = {"statement": (fact.statement,), "conditions": fact.conditions,
                                  "limitations": fact.limitations}
                        found = {field: [i for i, value in enumerate(values)
                                         if phrase in " ".join(value.split()).casefold()]
                                 for field, values in fields.items()}
                        if any(found.values()):
                            hits.append({"attribute_id": key, "fact": fact.to_dict(),
                                         "matched_fields": {k: v for k, v in found.items() if v}})
                if not hits:
                    continue
                row["evidence_matches"] = hits
            matches.append({**row, "rank": rank, "outcomes": {
                key: value["outcome"] for key, value in evaluations.items()
                if value["outcome"] != "skipped"}})
        return {**progress, "query": query, "match_count": len(matches), "candidates": matches,
                **({"evidence_query": evidence, "attribute_id": attribute} if evidence is not None else {}),
                "note": "Ranks compare the available evidence across all remaining editions. "
                        "Ties share a rank. A search changes only the display. "
                        "A high rank alone does not establish suitability."}

    @staticmethod
    def _scope_previews(candidate, answer):
        """Try each compatible finding's missing details against the entire edition."""
        if answer.context_actions:
            return []
        resets = bool(answer.applicability_confirmation)
        if resets:
            if not any(_rejected_grant(f, answer) for f in candidate.facts.get(answer.attribute_id, ())):
                return []
            # A real scope edit invalidates every prior decision on this answer.
            answer = dataclass_replace(answer, applicability_confirmation=None)
        previews = []
        seen = set()
        for fact in candidate.facts.get(answer.attribute_id, ()):
            if (fact.qualification not in {"synthetic", "selected-sces"}
                    or fact.state in {"unresolved", "not_addressed"}
                    or _fact_outcome(fact, answer) == "inapplicable"):
                continue
            required = _required_context(fact)
            missing = tuple(sorted((k, v) for k, v in required.items() if k not in answer.context))
            if not missing or missing in seen:
                continue
            seen.add(missing)
            trial = dataclass_replace(answer, context={**answer.context, **dict(missing)})
            evaluation = _evaluate_one(candidate, trial, include_evidence=False)
            remaining = []
            if evaluation["outcome"] in {"conditional", "unknown"}:
                for finding in candidate.facts[answer.attribute_id]:
                    if (finding.conditions and _required_context(finding).keys() <= trial.context.keys()
                            and _fact_outcome(finding, trial) == "conditional"):
                        remaining.append({"claim": dict(finding.claim) if finding.claim else None,
                                          "conditions": list(finding.conditions)})
            previews.append({"details": dict(missing), "outcome": evaluation["outcome"],
                             **({"clears_term_decisions": True} if resets else {}),
                             "reason": evaluation["reason"], "remaining_terms": remaining})
        return previews

    def _conditional_revisions(self, candidate, answer, active, *, answers=None):
        """Offer only same-direction choices supported by this edition as a whole."""
        answers = self.answers if answers is None else answers
        key = answer.attribute_id
        negative = answer.state in _NEGATIVE_PREDICATES
        target = answer.state if negative else "conditional"
        if target not in self.definitions[key].options or answer.context_actions:
            return []
        if not negative and (
                answer.direction not in {"grant", "duty"}
                or answer.state not in {"conditional", _requested_term("conditional", answer.direction)}):
            return []
        revisions = []
        for fact in candidate.facts.get(key, ()):
            if (fact.qualification not in {"synthetic", "selected-sces"} or not fact.conditions
                    or (fact.state != target if negative else fact.state not in {"conditional", "permit", "require"})
                    or (fact.state == "permit" and answer.direction != "grant")
                    or (fact.state == "require" and answer.direction != "duty")):
                continue
            context = {**_required_context(fact), **answer.context}
            # A different requirement needs fresh claim-specific review. Never
            # reuse confirmations or offer clearing them as the only change.
            trial = dataclass_replace(answer, state=target, conditions=tuple(fact.conditions),
                                      context=context, applicability_confirmation=None)
            if (answer.state == trial.state and answer.context == context
                    and set(answer.conditions) == set(trial.conditions)):
                continue
            if (_fact_outcome(fact, trial) != "supported"
                    or _evaluate_one(candidate, trial, include_evidence=False)["outcome"] != "supported"
                    or self._active_answers({**answers, key: trial}).keys() != active.keys()):
                continue
            action = {"action": "revise", "attribute_id": key, "state": target,
                      "strength": answer.strength, "conditions": list(trial.conditions), "context": context}
            option = {"claim": dict(fact.claim) if fact.claim else None, "action": action}
            prior = answer.applicability_confirmation
            if prior:
                option["clears_confirmations"] = [dict(item["claim"])
                                                  for item in (prior if isinstance(prior, list) else [prior])]
            revisions.append(option)
        return revisions

    @staticmethod
    def _projected_gaps(branch, candidate_id, outcomes):
        """Expand evidence only for unresolved or conflicting answers in the requested edition."""
        gaps = {}
        candidate = next(c for c in branch.snapshot.candidates if c.id == candidate_id)
        for key, outcome in outcomes.items():
            if outcome in {"supported", "skipped"}:
                continue
            answer = branch.answers[key]
            evaluation = _evaluate_one(candidate, answer)
            require(evaluation["outcome"] == outcome, "projected finding differs from ranking")
            gaps[key] = {"requested": answer.state, "strength": answer.strength,
                         "direction": answer.direction, **evaluation}
        return gaps

    def preview_conditional_action(self, action, *, candidate_id=None):
        """Evaluate the proposal for current survivors and rerank the full inventory in isolation."""
        key = action["attribute_id"]
        require(key in self.definitions and (action["state"] == "conditional"
                or (action["state"] in _NEGATIVE_PREDICATES and key in self.answers
                    and self.answers[key].state == action["state"]))
                and action["state"] in self.definitions[key].options and action["conditions"],
                "expected a conditional proposal with exact terms")
        branch = SelectionSession(self.snapshot)
        branch.answers = deepcopy(self.answers)
        branch.context_skips = self.context_skips.copy()
        apply = branch.revise if key in branch.answers else branch.answer
        apply(key, action["state"], strength=action["strength"],
              conditions=action["conditions"], context=action["context"])
        remaining = self.remaining_ids()
        records = branch._candidate_records(include_evidence=False, summary=True)
        outcomes = Counter(item["evaluations"][key]["outcome"] for item in records if item["id"] in remaining)
        detail = {}
        if candidate_id is not None:
            item = next((row for row in records if row["id"] == candidate_id), None)
            require(item is not None, "unknown candidate for conditional preview")
            states = {k: v["outcome"] for k, v in item["evaluations"].items()}
            detail["projected_gaps"] = self._projected_gaps(branch, candidate_id, states)
        return {"attribute_id": key, "remaining": len(remaining), **detail,
                "projected_result": self._projected_ranking(branch, records, remaining),
                "outcomes": {kind: outcomes[kind] for kind in sorted(_OUTCOMES)}}

    def _projected_ranking(self, branch, records, remaining):
        active = branch._active_answers()
        eligible, uncertain, leaders, recommended, top_count, status = branch._ranking(records, active)
        after = {item["id"] for item in eligible}
        changes = []
        if after != remaining:
            # Re-evaluate only editions crossing the mandatory exclusion boundary.
            # Other changes to rank or uncertainty are not exclusions.
            previous = self._active_answers()
            candidates = {c.id: c for c in self.snapshot.candidates}
            changed = after ^ remaining
            for record in records:
                identifier = record["id"]
                if identifier not in changed:
                    continue
                restored = identifier in after
                conflicts = []
                for key in sorted(previous.keys() | active.keys()):
                    old = previous.get(key)
                    new = active.get(key)
                    decisive = old if restored else new
                    if decisive is None or decisive.strength != "mandatory":
                        continue
                    before = (_evaluate_one(candidates[identifier], old, include_evidence=False)["outcome"]
                              if old else "inactive")
                    projected = record["evaluations"][key]["outcome"] if new else "inactive"
                    if (before if restored else projected) == "conflict":
                        conflicts.append({"attribute_id": key, "before": before, "after": projected})
                changes.append({"candidate_id": identifier, "name": record["name"],
                                "change": "restored" if restored else "newly_excluded",
                                "projected_tier": record["tier"], "mandatory_conflicts": conflicts})
        return {"status": status, "candidate_count": len(after),
                "restored": len(after - remaining), "newly_excluded": len(remaining - after),
                "eligibility_changes": changes,
                "demonstrated_leaders": [{"candidate_id": r["id"], "name": r["name"]} for r in leaders],
                "top_evidence_tie_count": top_count, "uncertain_alternatives_count": len(uncertain),
                "recommended_id": recommended["id"] if recommended else None}

    def preview_conditional_revisions(self, candidate_id, numbers):
        """Preview an explicit set of displayed alternatives. Never accept them as a group."""
        view = self.assess_candidate(candidate_id)
        menu = view["conditional_revisions"]
        require(isinstance(numbers, (list, tuple)) and len(numbers) >= 2
                and all(type(n) is int and 1 <= n <= len(menu) for n in numbers),
                "choose two or more displayed revision numbers")
        proposals = [{"number": n, **menu[n - 1]} for n in sorted(numbers)]
        keys = {p["action"]["attribute_id"] for p in proposals}
        require(len(keys) == len(proposals), "choose only one alternative per answer")
        branch = SelectionSession(self.snapshot)
        branch.answers = deepcopy(self.answers)
        branch.context_skips = self.context_skips.copy()
        active = self._active_answers()
        for proposal in proposals:
            action = proposal["action"]
            key = action["attribute_id"]
            branch.revise(key, action["state"], strength=action["strength"],
                          conditions=action["conditions"], context=action["context"])
            require(branch._active_answers().keys() == active.keys(),
                    "these revisions change the active questions; inspect them separately")
        records = branch._candidate_records(include_evidence=False, summary=True)
        projected = next(item for item in records if item["id"] == candidate_id)
        outcomes = {k: v["outcome"] for k, v in projected["evaluations"].items()}
        require(all(outcomes[k] == "supported" for k in keys), "combined terms no longer match this edition")
        remaining = self.remaining_ids()
        joint = Counter()
        for item in records:
            if item["id"] in remaining:
                states = {item["evaluations"][k]["outcome"] for k in keys}
                joint["conflict" if "conflict" in states else
                      "supported" if states == {"supported"} else "open"] += 1
        gaps = self._projected_gaps(branch, candidate_id, outcomes)
        return {"candidate_id": candidate_id, "proposals": proposals,
                "projected_gaps": gaps,
                "joint_outcomes": {k: joint[k] for k in ("supported", "conflict", "open")},
                "knowledge_revision": self.snapshot.revision, "knowledge_qualification": self.snapshot.qualification,
                "assumes_no_further_confirmations": True, "prior_tier": view["candidate"]["tier"],
                "projected_tier": projected["tier"], "projected_outcomes": outcomes,
                "projected_result": self._projected_ranking(branch, records, remaining)}

    def _revision_menu(self, candidate, active, evaluations):
        """Keep the proposal numbers in tie previews and 'consider' identical."""
        menu = [option for key, answer in active.items()
                if answer.state != "no_preference" and evaluations[key]["outcome"] in {"conditional", "unknown"}
                for option in self._conditional_revisions(candidate, answer, active)]
        # Extend the menu without renumbering existing proposals.
        return sorted(menu, key=lambda option: (option["action"]["state"] in _NEGATIVE_PREDICATES,
                                                "clears_confirmations" in option))

    def _review_options(self, record, active, candidate):
        reviews, grant_reviews = [], []
        if record["tier"] != "excluded":
            for key, answer in active.items():
                if answer.context_actions or (answer.state == "conditional" and not answer.conditions):
                    continue
                requested = _requested_term(answer.state, answer.direction)
                prior = answer.applicability_confirmation
                previous = prior if isinstance(prior, list) else [prior] if prior else []
                if requested == "permit" and answer.direction == "grant" and answer.strength == "mandatory":
                    grants = _opposing_terms((candidate,), key, "prohibit", answer.context, previous)
                    if grants:
                        grant_reviews.append({"attribute_id": key, "terms": grants,
                                              "requested_conditions": list(answer.conditions)})
                if not record["evaluations"][key].get("possible_conflict"):
                    continue
                terms = _opposing_terms((candidate,), key, requested, answer.context, previous,
                                        conditional=bool(answer.conditions))
                if terms:
                    reviews.append({"attribute_id": key, "requested": requested, "terms": terms,
                                    "overlap": ({"state": requested, "conditions": list(answer.conditions)}
                                                if answer.conditions else None)})
        return reviews, grant_reviews

    def leading_check_records(self):
        """Restrict optional term review to the current best evidence score."""
        records = self._candidate_records(include_evidence=False, summary=True)
        eligible, _, _, _, count, _ = self._ranking(records, self._active_answers())
        return eligible[:count]

    def leading_term_options(self):
        """Find independent alternatives for every open answer, without changing the interview."""
        active = self._active_answers()
        return self._term_options(self.leading_check_records(), active, remaining=False)

    def remaining_term_options(self):
        """Find previews across surviving editions without dropping stated conditions."""
        records = self._candidate_records(include_evidence=False, summary=True)
        return self._term_options([r for r in records if r["tier"] != "excluded"],
                                  self._active_answers(), remaining=True)

    def _term_options(self, records, active, *, remaining):
        candidates = {c.id: c for c in self.snapshot.candidates}
        options = []
        for record in records:
            evaluations = record["evaluations"]
            pending = [k for k, a in active.items() if a.state != "no_preference"
                       and evaluations[k]["outcome"] != "supported"]
            if not pending or any(evaluations[k]["outcome"] not in {"conditional", "unknown"}
                                  or (not remaining and active[k].applicability_confirmation) for k in pending):
                continue
            menu = self._revision_menu(candidates[record["id"]], active, evaluations)
            keys = [p["action"]["attribute_id"] for p in menu]
            if len(keys) != len(pending) or set(keys) != set(pending):
                continue
            # Each option is supported separately. Only the existing preview
            # checks their combined activation and effect on other editions.
            item = {"candidate_id": record["id"], "name": record["name"],
                    "attributes": keys, "numbers": list(range(1, len(keys) + 1))}
            if remaining:
                if any(not set(active[k].conditions).issubset(p["action"]["conditions"])
                       for k, p in zip(keys, menu, strict=True)):
                    continue
                item["would_clear"] = {k: p["clears_confirmations"]
                                       for k, p in zip(keys, menu, strict=True) if p.get("clears_confirmations")}
            options.append(item)
        return {"knowledge_revision": self.snapshot.revision,
                "knowledge_qualification": self.snapshot.qualification,
                ("remaining_count" if remaining else "leader_count"): len(records),
                "individual_options": options, "combined_effect_checked": False}

    def conflict_checks(self, records=None, *, candidate_id=None, attribute=None):
        """Yield exact terms whose confirmation alone would exclude this edition."""
        yield from self._single_term_checks(records, candidate_id, attribute, grants=False)

    def grant_checks(self, records=None, *, candidate_id=None, attribute=None):
        """Yield offers whose explicit rejection alone would exclude this edition."""
        yield from self._single_term_checks(records, candidate_id, attribute, grants=True)

    def unresolved_grant_pair(self, leaders):
        """Start with a simple shared check, independent of interview order."""
        if len(leaders) != 2 or any(row["tier"] != "unresolved" for row in leaders):
            return None
        ids = [row["id"] for row in leaders]
        pairs = self.paired_grant_options(*ids)
        if not pairs:
            return None
        # Both grants are individually actionable on every returned topic.
        # Break equal complexity ties by catalog order, never by edition.
        keys = [key for key in self.definitions if key in pairs]
        keys.sort(key=lambda key: self.definitions[key].complexity)
        return {"candidate_ids": ids, "attribute_ids": keys}

    def paired_grant_checks(self, left, right, attribute):
        """Offer two individually actionable grants for one required permission."""
        if attribute not in self.definitions:
            return []
        return self.paired_grant_options(left, right, attribute).get(attribute, [])

    def paired_grant_options(self, left, right, attribute=None):
        return self.shortlist_grant_options((left, right), attribute)

    def shortlist_grant_options(self, identifiers, attribute=None):
        """Group decisive checks in one pass per edition, preserving answer order."""
        if len(identifiers) < 2 or len(set(identifiers)) != len(identifiers):
            return {}
        sides = []
        for identifier in identifiers:
            choices = {}
            for option in self.grant_checks(candidate_id=identifier, attribute=attribute):
                choices.setdefault(option["attribute_id"], []).append(option)
            sides.append(choices)
        result = {}
        for key in sides[0]:
            if not all(len(side.get(key, ())) == 1 for side in sides):
                continue
            checks = [side[key][0] for side in sides]
            claims = [check["terms"][0]["claim"] for check in checks]
            if len({(c["id"], c["revision"]) for c in claims}) == len(checks):
                result[key] = checks
        return result

    def grant_period_examples(self, leaders=None):
        """Locate time wording for inspection. A duration can govern an unrelated duty."""
        if leaders is None:
            leaders = self.leading_check_records()
        return self.period_examples_from_checks(self.grant_checks(leaders))

    @staticmethod
    def period_examples_from_checks(checks):
        examples = []
        seen = set()
        for number, check in enumerate(checks, 1):
            term, = check["terms"]
            if term["candidate_id"] in seen:
                continue
            for field, texts in (("statement", [term["statement"]]), ("conditions", term["conditions"])):
                for text in texts:
                    match = _NUMBERED_PERIOD.search(" ".join((text or "").split()))
                    if match:
                        examples.append({"leader_check": number, "attribute_id": check["attribute_id"], "field": field,
                                         "wording": match.group(), "term": term})
                        seen.add(term["candidate_id"])
                        break
                if term["candidate_id"] in seen:
                    break
            if len(examples) == 3:
                break
        return examples

    def _single_term_checks(self, records, candidate_id, attribute, *, grants):
        active = {k: a for k, a in self._active_answers().items()
                  if (attribute is None or k == attribute)
                  and a.strength == "mandatory" and a.state != "no_preference"
                  and (not grants or (a.direction == "grant" and _requested_term(a.state, a.direction) == "permit"))}
        if not active:
            return
        if candidate_id is not None:
            records = self._candidate_records(include_evidence=True, candidate_id=candidate_id)
        elif records is None:
            records = self._candidate_records(include_evidence=False, summary=True)
        candidates = {c.id: c for c in self.snapshot.candidates}
        for record in records:
            if record["tier"] == "excluded" or (not grants and not record["possible_conflicts"]):
                continue
            candidate = candidates[record["id"]]
            keys = active if grants else {k: active[k] for k in record["possible_conflicts"] if k in active}
            conflicts, offers = self._review_options(record, keys, candidate)
            for review in (offers if grants else conflicts):
                key = review["attribute_id"]
                answer = active[key]
                prior = answer.applicability_confirmation
                previous = prior if isinstance(prior, list) else [prior] if prior else []
                for term in review["terms"]:
                    decision = {k: term[k] for k in ("claim", "conditions", "context")}
                    if grants:
                        decision.update(reject_grant=True, requested_conditions=review["requested_conditions"])
                    else:
                        decision["confirmed"] = True
                        if review["overlap"]:
                            decision["overlap"] = review["overlap"]
                    trial = dataclass_replace(answer, applicability_confirmation=[*previous, decision])
                    # Evaluate all sibling findings. An opposing term can
                    # still leave the cell unresolved after confirmation.
                    if _evaluate_one(candidate, trial, include_evidence=False)["outcome"] == "conflict":
                        yield {**review, "terms": [term]}

    def comparison_reviews(self, candidate_id, attribute=None):
        """Offer the same decisions as assess without computing unrelated previews."""
        active = self._active_answers()
        if not any(answer.strength == "mandatory" and answer.state != "no_preference"
                   for answer in active.values()):
            return []
        record, = self._candidate_records(include_evidence=True, candidate_id=candidate_id)
        candidate = next(item for item in self.snapshot.candidates if item.id == candidate_id)
        terms, grants = self._review_options(record, active, candidate)
        return [{"candidate_id": candidate_id, "attribute_id": row["attribute_id"], "kind": kind,
                 "claims": [term["claim"] for term in row["terms"]]}
                for kind, group in (("opposing_term", terms), ("grant", grants))
                for row in group if attribute is None or row["attribute_id"] == attribute]

    def assess_candidate(self, candidate_id: str):
        """Inspect one edition without changing the population or inferring missing answers."""
        detail = self._assessment_detail(candidate_id)
        return {**self.progress(), **detail}

    def assess_candidates(self, identifiers):
        """Evaluate a shortlist with one shared interview and one progress calculation."""
        require(isinstance(identifiers, (list, tuple)) and len(identifiers) >= 2
                and all(isinstance(i, str) for i in identifiers)
                and len(set(identifiers)) == len(identifiers), "choose distinct editions to assess")
        details = [self._assessment_detail(i) for i in identifiers]
        rows = []
        for key, answer in self._active_answers().items():
            if answer.state == "no_preference":
                continue
            cells = []
            for detail in details:
                candidate = detail["candidate"]
                evaluation = candidate["evaluations"][key]
                partial = self._partial_answer(evaluation)
                cells.append({"candidate_id": candidate["id"],
                              "outcome": evaluation["outcome"],
                              **{flag: evaluation[flag] for flag in ("possible_conflict", "grant_evidence_gap",
                                                                     "restriction_evidence_gap", "duty_evidence_gap")
                                 if flag in evaluation},
                              **({"partial_coverage": True} if partial else {}),
                              "grant_review": any(g["attribute_id"] == key
                                                  for g in detail.get("grant_reviews", ()))})
            rows.append({"attribute_id": key, "strength": answer.strength,
                         "requested": answer.state, "cells": cells})
        return {**self.progress(), "assessment_rows": rows, "assessments": details}

    def _assessment_detail(self, candidate_id):
        profile = self.inspect_profile(candidate_id)
        record, = self._candidate_records(include_evidence=True, candidate_id=candidate_id)
        active = self._active_answers()
        states = {key: answer.state for key, answer in active.items()}
        followups = []
        for cell in profile["cells"]:
            key = cell["attribute_id"]
            definition = self.definitions[key]
            if key in self.answers or not definition.applies(states, self.definitions):
                continue
            parents = {parent for group in (definition.activate_when, definition.activate_any)
                       for parent, options in group.items() if parent in states and
                       definition.prerequisite_matches(parent, states[parent], self.definitions, states=options)}
            if parents:
                followups.append({**cell, "related_answers": sorted(parents)})
        reviews = []
        grant_reviews = []
        scope_previews = []
        revisions = []
        if record["tier"] != "excluded":
            candidate = next(item for item in self.snapshot.candidates if item.id == candidate_id)
            revisions = self._revision_menu(candidate, active, record["evaluations"])
            for key, answer in active.items():
                if record["evaluations"][key]["outcome"] in {"conditional", "unknown"}:
                    options = self._scope_previews(candidate, answer)
                    if options:
                        scope_previews.append({"attribute_id": key, "options": options})
            reviews, grant_reviews = self._review_options(record, active, candidate)
        links = self._related_questions(profile, record["evaluations"])
        return {
            "candidate": record, "pending_term_reviews": reviews,
            **({"related_questions": links} if links else {}),
            **({"grant_reviews": grant_reviews} if grant_reviews else {}),
            "scope_previews": scope_previews,
            "conditional_revisions": revisions,
            "unanswered_followups": followups,
            "note": "This assessment covers your active answers only. Related questions are "
                    "unanswered and do not affect the result. Check each finding's scope and conditions.",
        }


    def _unlock_signal(self, attribute_id, score_for, memo, seen=frozenset(), possible=None):
        """Best information reachable under every prerequisite on a question path."""
        if attribute_id in seen:
            return None
        if possible is None:
            possible = {key: (frozenset((self.answers[key].state,))
                              if key in self.answers else frozenset(definition.options))
                        for key, definition in self.definitions.items()}
        memo_key = (attribute_id, tuple(sorted(
            (key, tuple(sorted(states))) for key, states in possible.items())))
        if memo_key in memo:
            return memo[memo_key]
        seen = seen | {attribute_id}
        best = None

        def constrain_ancestors(identifier, choices, via):
            # A child can require every activate_when parent and one
            # activate_any parent. Explore feasible OR paths while intersecting
            # shared ancestor choices, so an impossible path earns no score.
            budget = [256]

            def search(pending, choices, visited):
                budget[0] -= 1
                if budget[0] < 0:
                    return []
                if not pending:
                    return [choices]
                current, forced = pending[-1]
                pending = pending[:-1]
                if current in visited:
                    return search(pending, choices, visited)
                visited = visited | {current}
                definition = self.definitions[current]
                narrowed = dict(choices)
                for parent, states in definition.activate_when.items():
                    eligible = frozenset(
                        state for state in narrowed[parent]
                        if definition.prerequisite_matches(
                            parent, state, self.definitions, states=states))
                    if not eligible:
                        return []
                    narrowed[parent] = eligible
                    pending = pending + [(parent, None)]
                alternatives = (definition.activate_any.items()
                                if forced is None else ((forced, definition.activate_any[forced]),))
                if not definition.activate_any:
                    return search(pending, narrowed, visited)
                paths = []
                for parent, states in alternatives:
                    eligible = frozenset(
                        state for state in narrowed[parent]
                        if definition.prerequisite_matches(
                            parent, state, self.definitions, states=states))
                    if not eligible:
                        continue
                    branch = dict(narrowed)
                    branch[parent] = eligible
                    paths.extend(search(pending + [(parent, None)], branch, visited))
                    if len(paths) >= 32:
                        break
                return paths[:32]

            return search([(identifier, via)], dict(choices), frozenset())

        for child in self.snapshot.definitions:
            if attribute_id not in child.activate_when and attribute_id not in child.activate_any:
                continue
            via = attribute_id if attribute_id in child.activate_any else None
            for narrowed in constrain_ancestors(child.id, possible, via):
                direct = None if child.id in self.answers else score_for(child.id)
                nested = self._unlock_signal(child.id, score_for, memo, seen, narrowed)
                for item in (direct, nested):
                    if item is not None and (best is None or item["score"] > best["score"]):
                        best = item
        memo[memo_key] = best
        return best

    def next_question(self):
        return self._next_question(None)

    def _leader_splits(self, choices, active, population_size):
        """Break close question scores with evidence from a strict subset of tied leaders."""
        if len(choices) < 2 or population_size < 3:
            return {}
        substantive = {key: a for key, a in active.items() if a.state != "no_preference"}
        if not substantive:
            return {}
        # Skipping unrelated topics cannot rerank the same population.
        if self._leader_answers != substantive:
            _, leaders = self.comparison_candidates()
            ids = {row["id"] for row in leaders}
            if ids != self._leader_ids:
                self._leader_scores.clear()
                self._leader_ids = ids
            self._leader_answers = deepcopy(substantive)
        if not self._leader_ids or len(self._leader_ids) == population_size:
            return {}
        candidates = [c for c in self.snapshot.candidates if c.id in self._leader_ids]
        splits = {}
        for item in choices:
            key = item["attribute_id"]
            definition = self.definitions[key]
            cached = self._leader_scores.get(key)
            if cached and cached[0] is definition:
                splits[key] = cached[1]
                continue
            groups = {}
            for candidate in candidates:
                for scope, fact in _isolated_findings(candidate.facts.get(key, ())):
                    groups.setdefault(scope, []).append(fact)
            probes = [SelectionAnswer(key, state, direction=_question_direction(definition))
                      for state in definition.options if state != "no_preference"]
            splits[key] = self._scoped_split(groups, probes)
            self._leader_scores[key] = definition, splits[key]
        return splits

    def _next_question(self, records):
        if not self.topics_first:
            applicability = self._next_applicability_question(records)
            if applicability is not None:
                return applicability
        active = self._active_answers()
        states = {key: answer.state for key, answer in active.items()}
        if records is None:
            records = self._candidate_records(include_evidence=False)
        candidates = [item for item in records if item["tier"] != "excluded"]
        # Direct discrimination uses only the frozen facts, definition and
        # eligible IDs. Recompute applicability and prerequisite paths for
        # every answer, even when the same licenses remain in contention.
        population = tuple(sorted(item["id"] for item in candidates))
        if self._score_snapshot is not self.snapshot or population != self._score_population:
            self._score_snapshot = self.snapshot
            self._score_population = population
            self._direct_scores.clear()
            self._leader_answers.clear()
            self._leader_ids.clear()
            self._leader_scores.clear()
        unlock_scores = {}

        def score_for(identifier):
            definition = self.definitions[identifier]
            entry = self._direct_scores.get(identifier)
            if entry is None or entry[0] is not definition:
                entry = definition, self._score_question(definition, candidates)
                self._direct_scores[identifier] = entry
            return entry[1]

        scores = []
        for definition in self.snapshot.definitions:
            if definition.id in self.answers or not definition.applies(states, self.definitions):
                continue
            item = score_for(definition.id)
            unlock = self._unlock_signal(definition.id, score_for, unlock_scores)
            if unlock is not None:
                unlock_score = 0.5 * unlock["score"] / (
                    1 + 0.3 * (definition.complexity - 1))
                if item is None:
                    item = {"attribute_id": definition.id, "score": unlock_score,
                            "information": 0, "known_candidates": 0,
                            "unknown_candidates": len(candidates),
                            "distinct_known_states": 0,
                            "complexity": definition.complexity,
                            "scoped_candidates": 0}
                else:
                    item = {**item, "score": max(item["score"], unlock_score)}
            if item is not None:
                scores.append(item)
        if not scores:
            return self._next_applicability_question(records) if self.topics_first else None
        best = max(item["score"] for item in scores)
        # Comparable information values favor shorter, simpler questions.
        near = [item for item in scores if item["score"] >= 0.95 * best]
        simplest = min(item["complexity"] for item in near)
        choices = [item for item in near if item["complexity"] == simplest]
        splits = self._leader_splits(choices, active, len(candidates))
        chosen = min(choices, key=lambda item: (-splits.get(item["attribute_id"], 0),
                                                -item["score"], item["attribute_id"]))
        return {**self._question_content(self.definitions[chosen["attribute_id"]]),
                "selection_score": round(chosen["score"], 8),
                "known_candidates": chosen["known_candidates"],
                "unknown_candidates": chosen["unknown_candidates"],
                "distinct_known_states": chosen["distinct_known_states"],
                "scoped_candidates": chosen["scoped_candidates"]}

    def question_for(self, attribute_id):
        """Open an applicable unanswered question without overriding activation rules."""
        require(attribute_id in self.definitions, f"unknown attribute: {attribute_id}")
        require(attribute_id not in self.answers, f"use revise for an existing answer: {attribute_id}")
        definition = self.definitions[attribute_id]
        states = {key: answer.state for key, answer in self._active_answers().items()}
        require(definition.applies(states, self.definitions), f"question is not active: {attribute_id}")
        return self._question_content(definition)

    def _question_content(self, definition):
        question = definition.to_dict()
        # Selected term claims do not qualify arbitrary catalog consequences.
        if self.snapshot.question_vocabulary_qualification not in {"selected-sces", "synthetic"}:
            question["consequences"] = {}
            question["option_labels"] = {
                option: DEFAULT_DECISION_LABELS.get(option, option.replace("_", " "))
                for option in definition.options}
        return question

    def progress(self):
        return self._progress(self._candidate_records(include_evidence=False))

    def _progress(self, records):
        eligible = [item for item in records if item["tier"] != "excluded"]
        gaps = [
            {"id": candidate.id, "name": candidate.name, **candidate.documentary_fields()}
            for candidate in self.snapshot.candidates
            if candidate.kind == "license" and candidate.state == "active"
            and not any(fact.state not in {"not_addressed", "unresolved", "inapplicable"}
                        for facts in candidate.facts.values() for fact in facts)]
        gaps.sort(key=lambda item: item["id"])
        next_question = self._next_question(records)
        optional = []
        if next_question is None and eligible:
            # Identical facts cannot separate editions, but a mandatory
            # requirement may still conflict with every remaining edition.
            ids = {item["id"] for item in eligible}
            supported = {key for candidate in self.snapshot.candidates if candidate.id in ids
                         for key, facts in candidate.facts.items()
                         if any(f.state not in {"not_addressed", "unresolved", "inapplicable"} for f in facts)}
            states = {key: answer.state for key, answer in self._active_answers().items()}
            optional = [{"id": d.id, "question": d.question} for d in self.snapshot.definitions
                        if d.id in supported and d.id not in self.answers
                        and d.applies(states, self.definitions)]
        return {
            "knowledge_revision": self.snapshot.revision,
            "knowledge_qualification": self.snapshot.qualification,
            "question_vocabulary_qualification": self.snapshot.question_vocabulary_qualification,
            "population_count": len(records), "candidate_count": len(eligible),
            "candidates_without_decision_facts": len(gaps),
            "decision_gap_candidates": gaps,
            "tiers": {tier: sum(item["tier"] == tier for item in records)
                      for tier in ("demonstrated", "conditional", "unresolved",
                                   "preference_conflict", "unassessed", "excluded")},
            **self._saved_inputs(),
            "next_question": next_question,
            "optional_requirements": optional,
            "complete": next_question is None,
        }

    def _revision_options(self, records, active):
        """Preview single skips using the same mandatory exclusions as the live session."""
        population = {row["id"] for row in records}
        excluded = {
            key: {row["id"] for row in records
                  if row["evaluations"][key]["outcome"] == "conflict"}
            for key, answer in active.items()
            if answer.strength == "mandatory" and answer.state != "no_preference"}
        conflicts = [key for key, ids in excluded.items() if ids]
        options = []
        for key, answer in active.items():
            if answer.state == "no_preference" or "no_preference" not in self.definitions[key].options:
                continue
            revised = self._active_answers({
                **self.answers, key: SelectionAnswer(key, "no_preference", answer.strength)})
            remaining = population.copy()
            for detail, choice in revised.items():
                if choice.strength != "mandatory" or choice.state == "no_preference":
                    continue
                # A revision may revive a previously inactive saved detail.
                if detail not in excluded:
                    excluded[detail] = {
                        item.id for item in self.snapshot.candidates if item.id in population
                        and _evaluate_one(item, choice, include_evidence=False)["outcome"] == "conflict"}
                remaining.difference_update(excluded[detail])
            if remaining:
                options.append({"attribute": key, "state": "no_preference",
                                "candidate_count": len(remaining),
                                "deactivated": sorted(active.keys() - revised.keys()),
                                "reactivated": sorted(revised.keys() - active.keys())})
        return conflicts, options

    def comparison_eligibility(self, candidate_id):
        """Explain mandatory exclusions even when Compare focuses on another topic."""
        active = self._active_answers()
        records = self._candidate_records(include_evidence=True, candidate_id=candidate_id)
        require(len(records) == 1, "expected one active license")
        record = records[0]
        conflicts = []
        for key, evaluation in sorted(record["evaluations"].items()):
            answer = active[key]
            if answer.strength != "mandatory" or evaluation["outcome"] != "conflict":
                continue
            evidence = [row for row in evaluation["evidence"] if row["evaluation_outcome"] == "conflict"]
            prior = answer.applicability_confirmation
            decisions = prior if isinstance(prior, list) else [prior] if prior else []
            claims = [row["claim"] for row in evidence if row.get("claim")]
            if any(item.get("confirmed") for item in decisions):
                candidate = next(c for c in self.snapshot.candidates if c.id == candidate_id)
                confirmed = [detail["claim"] for _, detail in _confirmed_terms(candidate, answer)
                             if detail["matches_confirmation"] and detail["evaluation_outcome"] == "conflict"]
            else:
                confirmed = []
            conflicts.append({"attribute_id": key, "requested": answer.state,
                              "conditions": list(answer.conditions), "reason": evaluation["reason"],
                              **({"confirmed_claims": confirmed} if confirmed else {}),
                              "claims": claims, "rejected_grants": [
                                  dict(item["claim"]) for item in decisions
                                  if item.get("reject_grant") and item["claim"] in claims]})
        return {"candidate_id": candidate_id, "tier": record["tier"], "mandatory_conflicts": conflicts}

    def comparison_candidates(self):
        remaining, leaders, _ = self.comparison_standings()
        return remaining, leaders

    def comparison_standings(self):
        """Resolve remaining editions and evidence leaders in a single ranking pass."""
        active = self._active_answers()
        if not any(answer.state != "no_preference" for answer in active.values()):
            return self.remaining_ids(), [], {}
        records = self._candidate_records(include_evidence=False, summary=True)
        eligible, _, _, _, count, _ = self._ranking(records, active)
        scores = {r["id"]: _evidence_score(r) for r in eligible}
        return set(scores), eligible[:count] if count > 1 else [], scores

    @staticmethod
    def comparison_ranking(scores, left, right):
        """Describe only the requested pair, without implying overall leadership."""
        a, b = scores[left], scores[right]
        basis = next((field for field, x, y in zip(_EVIDENCE_FIELDS, a, b, strict=True)
                      if x != y), None)
        return {"ahead": None if a == b else left if a < b else right, "ranking_basis": basis}

    def example_tied_pair(self, leaders):
        require(len(leaders) > 1, "No tied leaders to inspect. Use compare FIRST SECOND for a specific pair.")
        contrast = self._tie_comparison(leaders, self._active_answers())
        examples = contrast["examples"] if contrast else leaders[:2]
        return [row["id"] for row in examples]

    def tied_requirement(self, leaders, *, attribute=None):
        """Return an inspection example, never a score or an inferred answer."""
        # An unrelated evidence gap can leave the whole edition unresolved.
        # Require conditional outcomes on the actual topic for every leader.
        if len(leaders) > 1 and leaders[0]["tier"] in {"conditional", "unresolved"}:
            return self._tie_comparison(leaders, self._active_answers(), conditional_requirement=True,
                                        attribute=attribute)
        return None

    @staticmethod
    def _answer_contrast(definition, scope, entries):
        """Look for a supported or conditional alternative to a conflict, with or without scope."""
        best = None
        for state in definition.options:
            if state in {"conditional", "no_preference"}:
                continue
            probe = SelectionAnswer(definition.id, state, context=dict(scope),
                                    direction=_question_direction(definition))
            groups = {}
            for candidate, fact in entries:
                groups.setdefault(_fact_outcome(fact, probe), []).append((candidate, fact))
            if not groups.get("conflict"):
                continue
            alternative = groups.get("supported") or groups.get("conditional")
            if not alternative:
                continue
            priority = ("supported" not in groups, -len(groups["conflict"]) * len(alternative))
            if best is None or priority < best[0]:
                best = priority, probe, [alternative, groups["conflict"]]
        return best

    def _diagnose_tie(self, left_id, right_id, leaders, *, pair=None, remaining=None):
        """Explain one tied pair without granting a score to a missing answer."""
        if pair is None:
            pair = self.compare_profiles(left_id, right_id)
        active = self._active_answers()
        states = {key: item.state for key, item in active.items()}
        reasons = {}
        scoped_only = []
        candidates = {c.id: c for c in self.snapshot.candidates}
        sides = {"left": candidates[left_id], "right": candidates[right_id]}
        for row in pair["rows"]:
            key, kind = row["attribute_id"], row["classification"]
            if row["relevance"] != "other":
                if kind == "edition_label_only":
                    cause = "edition_label_only"
                elif kind == "equivalent_findings":
                    cause = "matching_evaluated_findings"
                elif kind in {"insufficient_evidence", "unresolved"}:
                    cause = "insufficient_evidence"
                elif kind in {"conditional_difference", "scope_difference", "textual_treatment"}:
                    cause = "scope_or_detail_review"
                else:
                    cause = "ranking_review"
            elif (kind == "unresolved" and key not in self.answers
                  and self.definitions[key].applies(states, self.definitions)
                  and any(len(c.facts.get(key, ())) > 1 for c in sides.values())):
                # The whole row stays unresolved. Only an isolated term may
                # distinguish a narrower, explicitly stated situation.
                scoped_only.append(key)
                continue
            elif (kind in {"insufficient_evidence", "unresolved", "equivalent_findings"}
                  or row["comparison"] == "candidate_name_only_in_wording"):
                continue
            elif key in active:
                cause = "no_preference"
            elif self.definitions[key].applies(states, self.definitions):
                cause = "unanswered_difference"
            else:
                cause = "outside_active_questions"
            reasons.setdefault(cause, []).append(key)
        diagnosis = {"left": left_id, "right": right_id, "reasons": reasons}
        # Different observations need not be distinguishable by a catalog
        # answer. Probe only active, unanswered questions with no invented
        # context, applicability confirmation or acceptance of conditions.
        for key in (*reasons.get("unanswered_difference", ()), *scoped_only):
            definition = self.definitions[key]
            question = self._question_content(definition)
            outcomes = []
            uncertain = False
            for state in (() if key in scoped_only else definition.options):
                if state == "no_preference":
                    continue
                probe = SelectionAnswer(key, state, direction=_question_direction(definition))
                values = {side: _evaluate_one(candidates[diagnosis[side]], probe,
                                              include_evidence=False)["outcome"]
                          for side in ("left", "right")}
                if set(values.values()) & {"unknown", "inapplicable"}:
                    uncertain = True
                elif values["left"] != values["right"]:
                    counts = Counter(_evaluate_one(candidates[row["id"]], probe,
                                                   include_evidence=False)["outcome"] for row in leaders)
                    outcomes.append({"state": state, "label": question["option_labels"].get(state, state),
                                     "tied_outcomes": dict(sorted(counts.items())), **values})
            if outcomes:
                diagnosis.setdefault("question_previews", []).append({
                    "attribute_id": key, "question": definition.question, "answers": outcomes})
            else:
                if key not in scoped_only:
                    reason = "needs_scope_or_evidence" if uncertain else "same_basic_outcomes"
                    diagnosis.setdefault("question_limits", {}).setdefault(reason, []).append(key)
                probes = {}
                if key not in self.answers:
                    left, right = (dict(_isolated_findings(c.facts.get(key, ()))) for c in sides.values())
                    for scope in sorted(left.keys() & right.keys()):
                        entries = [(sides["left"], left[scope]), (sides["right"], right[scope])]
                        contrast = scope and self._answer_contrast(definition, scope, entries)
                        if contrast:
                            probes[scope] = contrast
                if probes:
                    # Keep the example aligned with the population-wide tie
                    # when two editions differ in several distinct situations.
                    preferred = None
                    if len(probes) > 1:
                        example = self._tie_comparison(leaders, active)
                        if example and example["attribute_id"] == key:
                            preferred = tuple(sorted(example["required_context"].items()))
                    scope = preferred if preferred in probes else min(probes, key=lambda k: (probes[k][0], len(k), k))
                    _, probe, _ = probes[scope]
                    # The lead can move outside the inspected group. Use the
                    # normal interview transition and rank the entire snapshot.
                    branch = SelectionSession(self.snapshot)
                    branch.answers = deepcopy(self.answers)
                    branch.context_skips = self.context_skips.copy()
                    branch.answer(key, probe.state, strength="preference", context=probe.context)
                    records = branch._candidate_records(include_evidence=False, summary=True)
                    original = {r["id"] for r in leaders}
                    results = {r["id"]: r["evaluations"][key]["outcome"]
                               for r in records if r["id"] in original}
                    if remaining is None:
                        remaining = self.remaining_ids()
                    diagnosis.setdefault("scoped_questions", []).append({
                        "attribute_id": key, "question": definition.question,
                        "state": probe.state, "label": question["option_labels"].get(probe.state, probe.state),
                        "context": dict(scope),
                        "tied_outcomes": dict(sorted(Counter(results.values()).items())),
                        "projected_result": self._projected_ranking(branch, records, remaining),
                        **{side: results[c.id] for side, c in sides.items()}})
                if key in scoped_only:
                    continue
                if key in self.answers or "conditional" not in definition.options:
                    continue
                proposal = SelectionAnswer(key, "conditional", direction=_question_direction(definition))
                future = {**active, key: proposal}
                for side in ("left", "right"):
                    candidate = candidates[diagnosis[side]]
                    other = "right" if side == "left" else "left"
                    for option in self._conditional_revisions(candidate, proposal, future):
                        action = {**option["action"], "action": "answer"}
                        trial = dataclass_replace(proposal, conditions=tuple(action["conditions"]),
                                                  context=action["context"])
                        evaluation = _evaluate_one(candidates[diagnosis[other]], trial, include_evidence=False)
                        if evaluation["outcome"] not in {"conditional", "conflict"}:
                            continue
                        # An edition-specific condition can single out its source
                        # without establishing a conflict anywhere else. Measure
                        # the proposed answer over the original tie, before any
                        # reranking or changes to the user's answers.
                        outcomes = Counter(_evaluate_one(candidates[row["id"]], trial,
                                                         include_evidence=False)["outcome"]
                                           for row in leaders)
                        menu = diagnosis.setdefault("conditional_questions", [])
                        menu.append({"side": side, "number": len(menu) + 1, "question": definition.question,
                                     "action": action, "claim": option["claim"], "other_evaluation": evaluation,
                                     "tied_outcomes": dict(sorted(outcomes.items()))})
        for rows, field in (("context_comparisons", "context_terms"), ("version_comparisons", "version_elections")):
            for comparison in pair.get(rows, ()):
                if (comparison["classification"] == "textual_treatment"
                        and not _matching_descriptions(pair, comparison["topic"], field=field)):
                    diagnosis.setdefault("unscored_context", []).append(comparison["topic"])
        for side in ("left", "right"):
            candidate = candidates[diagnosis[side]]
            evaluations = {r["attribute_id"]: r[side + "_evaluation"] for r in pair["rows"]
                           if "requirement" in r}
            menu = self._revision_menu(candidate, active, evaluations)
            # Link to a read-only combined preview only when there is no
            # choice between alternatives and no prerequisite changes.
            keys = [item["action"]["attribute_id"] for item in menu]
            if len(keys) > 1 and len(set(keys)) == len(keys):
                trial_answers = self.answers.copy()
                for key, proposal in zip(keys, menu, strict=True):
                    trial_answers[key] = dataclass_replace(active[key], state=proposal["action"]["state"])
                    if self._active_answers(trial_answers).keys() != active.keys():
                        break
                else:
                    diagnosis.setdefault("combined_previews", []).append({
                        "side": side, "numbers": list(range(1, len(keys) + 1)),
                        "attributes": keys,
                        "other_open_answers": [k for k, v in evaluations.items() if k not in keys
                                               and v["outcome"] in {"unknown", "inapplicable", "conditional"}]})
            for number, option in enumerate(menu, 1):
                action = option["action"]
                key = action["attribute_id"]
                trial = dataclass_replace(active[key], state=action["state"], context=action["context"],
                                          conditions=tuple(action["conditions"]), applicability_confirmation=None)
                outcomes = {s: _evaluate_one(candidates[diagnosis[s]], trial, include_evidence=False)
                            for s in ("left", "right")}
                if outcomes["left"]["outcome"] != outcomes["right"]["outcome"]:
                    diagnosis.setdefault("conditional_previews", []).append({
                        "side": side, "number": number, **option, "evaluations": outcomes})
        return diagnosis

    def _tie_comparison(self, leaders, active, *, conditional_requirement=False, attribute=None):
        """Pick an evidence contrast for inspection only, after ranking is final."""
        by_id = {item.id: item for item in self.snapshot.candidates}
        evaluations = {row["id"]: row["evaluations"] for row in leaders}
        states = {key: answer.state for key, answer in active.items()}
        best = None
        for definition in self.snapshot.definitions:
            key = definition.id
            if attribute is not None and attribute != key:
                continue
            answer = active.get(key)
            if conditional_requirement and (
                    answer is None or answer.strength != "mandatory" or answer.state == "no_preference"
                    or not all(row["evaluations"][key]["outcome"] == "conditional" for row in leaders)):
                continue
            if answer is None:
                if not definition.applies(states, self.definitions):
                    continue
            elif answer.state == "no_preference":
                continue
            groups = {}
            for row in leaders:
                candidate = by_id[row["id"]]
                facts = candidate.facts.get(key, ())
                if answer and row["evaluations"][key]["outcome"] in {"unknown", "inapplicable"}:
                    continue
                for scope, fact in _isolated_findings(facts):
                    if answer and len(facts) > 1 and dict(scope) != answer.context:
                        continue
                    groups.setdefault(scope, []).append((candidate, fact))
            for scope, entries in groups.items():
                if len(entries) < 2:
                    continue
                labels = Counter(fact.state for _, fact in entries)
                subjects = Counter(_grant_or_restriction(fact) for _, fact in entries)
                directional = len(labels) == 1 and {"permission", "restriction"} <= subjects.keys()
                buckets = {}
                for candidate, fact in entries:
                    if directional:
                        signature = _grant_or_restriction(fact)
                        if not signature:
                            continue
                    else:
                        signature = fact.state if len(labels) > 1 else _condition_signature(candidate, fact)
                    buckets.setdefault(signature, []).append((candidate, fact))
                if len(buckets) < 2:
                    continue
                # A different predicate can still produce the same evaluation
                # for everyone. Prefer an actual difference on an answer, then
                # an unanswered question with a demonstrated conflict.
                contrast = (self._answer_contrast(definition, scope, entries)
                            if key not in self.answers and len(labels) > 1 else None)
                outcomes = ({c.id: evaluations[c.id][key]["outcome"]
                             for group in buckets.values() for c, _ in group} if answer else {})
                different = len(set(outcomes.values())) > 1
                priority = (0 if different else 1 if contrast else 2,
                            len(labels) == 1 and not directional,
                            2 if answer is None else int(answer.strength != "mandatory"),
                            contrast[0] if contrast else (2, 0), len(scope) if contrast else 0,
                            -len(entries), definition.complexity, key, scope)
                if best is not None and priority >= best[0]:
                    continue
                groups_by_size = contrast[2] if contrast else sorted(buckets.values(), key=lambda group: -len(group))
                first, second = groups_by_size[0][0], groups_by_size[1][0]
                if different:
                    # A third group may contain the only supported answer.
                    # If all other groups agree with the first representative,
                    # the differing outcome must occur within the first group.
                    other = next((entry for group in groups_by_size[1:] for entry in group
                                  if outcomes[entry[0].id] != outcomes[first[0].id]), None)
                    if other is not None:
                        second = other
                    else:
                        first = next(entry for entry in groups_by_size[0]
                                     if outcomes[entry[0].id] != outcomes[second[0].id])
                if (len(labels) == 1 and not directional
                        and sorted(first[1].conditions) == sorted(second[1].conditions)):
                    continue
                examples = [{"id": candidate.id, "name": candidate.name,
                             "edition": candidate.edition, "state": fact.state,
                             **({"answer_outcome": outcomes[candidate.id]} if answer else {}),
                             **({"source_predicate": _grant_or_restriction(fact)} if directional else {}),
                             "conditions": list(fact.conditions), **candidate.documentary_fields()}
                            for candidate, fact in (first, second)]
                best = priority, {"attribute_id": key, "question": definition.question,
                                  "comparison": ("different_states" if len(labels) > 1 else
                                                 "different_source_predicates" if directional else "different_conditions"),
                                  "required_context": dict(scope), "compared_count": len(entries),
                                  "state_counts": dict(sorted(labels.items())), "examples": examples}, entries
        if best is None:
            return None
        _, comparison, entries = best
        # Group only the chosen scope. Labels alone can conceal hundreds of
        # different conditions. This is a reading aid, never a ranking input.
        groups = {}
        for candidate, fact in entries:
            signature = (fact.state, _grant_or_restriction(fact), _condition_signature(candidate, fact))
            groups.setdefault(signature, []).append(candidate.id)
        shown = {item["id"] for item in comparison["examples"]}
        comparison["wording_groups"] = [
            {"representative": next((i for i in ids if i in shown), ids[0]),
             "edition_count": len(ids), "edition_ids": ids}
            for ids in sorted(groups.values(), key=lambda ids: -len(ids))]
        compared = {candidate.id for candidate, _ in entries}
        comparison["uncompared_leader_ids"] = [row["id"] for row in leaders if row["id"] not in compared]
        return comparison

    @staticmethod
    def _partial_answer(evaluation):
        return evaluation["outcome"] == "unknown" and any(
            fact["evaluation_outcome"] == "unknown" and fact["state"] == "unresolved"
            and fact.get("projection", {}).get("source_predicate") == "partial-coverage"
            for fact in evaluation["evidence"])

    @staticmethod
    def _open_reason(evaluation):
        """Describe the edition's open answer without resolving it or guessing intent."""
        if evaluation["outcome"] != "unknown":
            return evaluation["outcome"]
        if not evaluation["evidence"]:
            return "no_finding"
        states = {fact["state"] for fact in evaluation["evidence"]
                  if fact["evaluation_outcome"] != "inapplicable"}
        if states == {"not_addressed"}:
            return "textual_silence"
        if states == {"unresolved"}:
            return "unresolved_finding"
        return "other_uncertainty"

    @staticmethod
    def _uncertainty_review(uncertain, active):
        """Count open comparisons across the population, before display truncation."""
        rows = {}
        findings = {}
        partial_ids = {}
        for item in uncertain:
            pending = [(key, evaluation["outcome"])
                       for key, evaluation in item["evaluations"].items()
                       if evaluation["outcome"] in {"unknown", "conditional", "inapplicable"}]
            gaps = [key for key, outcome in pending if active[key].strength == "mandatory"
                    and _mandatory_gap(item["evaluations"][key])]
            for key, outcome in pending:
                row = rows.setdefault(key, {
                    "attribute": key, "strength": active[key].strength,
                    "unknown": 0, "conditional": 0, "inapplicable": 0,
                    "edition_count": 0, "only_open_answer": 0, "example_id": item["id"],
                })
                row[outcome] += 1
                row["edition_count"] += 1
                if gaps == [key] and SelectionSession._partial_answer(item["evaluations"][key]):
                    partial_ids.setdefault(key, []).append(item["id"])
                reason = SelectionSession._open_reason(item["evaluations"][key])
                detail = findings.setdefault(key, {}).setdefault(reason, {
                    "count": 0, "example_id": item["id"], "only_open_answer": 0})
                detail["count"] += 1
                if len(pending) == 1:
                    if not detail["only_open_answer"]:
                        detail["example_id"] = item["id"]
                    detail["only_open_answer"] += 1
                    if not row["only_open_answer"]:
                        row["example_id"] = item["id"]
                    row["only_open_answer"] += 1
        ordered = sorted(rows.values(), key=lambda row: (
            row["strength"] != "mandatory", -row["only_open_answer"],
            -row["edition_count"], row["attribute"]))
        return ordered, [{**row, "reasons": findings[row["attribute"]],
                          **({"single_partial_gap_ids": partial_ids[row["attribute"]]}
                             if row["attribute"] in partial_ids else {})} for row in ordered]

    def _rank_comparison(self, first, alternative):
        """Explain an existing ranking with the same observations as standalone Compare."""
        pair = self.compare_profiles(first["id"], alternative["id"])
        differences = []
        for row in pair["rows"]:
            if "requirement" not in row:
                continue
            left, right = row["left_evaluation"], row["right_evaluation"]
            if (left["outcome"] == right["outcome"]
                    and left.get("possible_conflict") == right.get("possible_conflict")
                    and left.get("grant_evidence_gap") == right.get("grant_evidence_gap")
                    and left.get("restriction_evidence_gap") == right.get("restriction_evidence_gap")
                    and left.get("duty_evidence_gap") == right.get("duty_evidence_gap")):
                continue
            # Each candidate's evaluations already carry the complete evidence.
            # Link to those records without duplicating the full profiles.
            difference = {field: row[field] for field in (
                "attribute_id", "question", "relevance", "classification", "comparison",
                "left_evaluation", "right_evaluation")}
            difference["requested"] = row["requirement"]["state"]
            for side, candidate in (("left", first), ("right", alternative)):
                evidence = candidate["evaluations"][row["attribute_id"]]["evidence"]
                difference[side + "_claims"] = [fact["claim"] for fact in evidence
                                               if fact.get("claim") and fact["evaluation_outcome"] != "inapplicable"]
                outside = [fact["claim"] for fact in evidence
                           if fact.get("claim") and fact["evaluation_outcome"] == "inapplicable"]
                if outside:
                    difference[side + "_outside_scope_claims"] = outside
            differences.append(difference)
        scores = {item["id"]: _evidence_score(item) for item in (first, alternative)}
        basis = self.comparison_ranking(scores, first["id"], alternative["id"])["ranking_basis"]
        return {"left": first["id"], "right": alternative["id"], "ranking_basis": basis,
                "left_tier": first["tier"], "right_tier": alternative["tier"],
                "differences": differences}

    def _conditional_review_counts(self, leaders, active, keys):
        """Explain unresolved scope and terms once per edition, without rescoring."""
        candidates = {candidate.id: candidate for candidate in self.snapshot.candidates}
        counts = {}
        for key in sorted(keys):
            answer = active[key]
            missing = Counter()
            terms = conflicts = 0
            for leader in leaders:
                evaluation = leader["evaluations"][key]
                if evaluation["outcome"] != "conditional":
                    continue
                conflicts += bool(evaluation.get("possible_conflict"))
                dimensions = set()
                conditional = False
                facts = candidates[leader["id"]].facts[key]
                for fact, evidence in zip(facts, evaluation["evidence"], strict=True):
                    if evidence["evaluation_outcome"] != "conditional":
                        continue
                    scope = _confirmed_scope(fact, answer)
                    context = answer.context if scope is None else scope
                    dimensions.update(_required_context(fact, answer.context_actions).keys() - context.keys())
                    conditional |= bool(fact.conditions) or fact.state == "conditional"
                missing.update(dimensions)
                terms += conditional
            counts[key] = {"missing_scope": dict(sorted(missing.items())),
                           "conditional_terms": terms, "possible_conflicts": conflicts}
        return counts

    def result(self):
        records = self.inspect_candidates()
        active = self._active_answers()
        eligible, uncertain, front_runners, recommended, top_count, status = self._ranking(records, active)
        if recommended is not None:
            candidate = next(item for item in self.snapshot.candidates
                             if item.id == recommended["id"])
            recommended = {**recommended,
                           "known_terms": {key: [fact.to_dict() for fact in values]
                                           for key, values in sorted(candidate.facts.items())}}
        conflicts = []
        revision_options = []
        if not eligible:
            conflicts, revision_options = self._revision_options(records, active)
        contrast = self._tie_comparison(eligible[:top_count], active) if top_count > 1 else None
        # Keep inspection separate from the recommendation and from the
        # shared ranked records to which the CLI must not attach retrieval data.
        inspection = {}
        gaps = {}
        for key, answer in active.items():
            if answer.strength == "mandatory":
                count = sum(bool(row["evaluations"][key].get("grant_evidence_gap")) for row in uncertain)
                if count:
                    gaps[key] = count
        if gaps:
            inspection["mandatory_grant_gaps"] = gaps
        restriction_gaps = Counter(
            key for row in uncertain for key, answer in active.items()
            if answer.strength == "mandatory" and row["evaluations"][key].get("restriction_evidence_gap"))
        if restriction_gaps:
            inspection["mandatory_restriction_gaps"] = dict(restriction_gaps)
        duty_gaps = Counter(
            key for row in uncertain for key, answer in active.items()
            if answer.strength == "mandatory" and row["evaluations"][key].get("duty_evidence_gap"))
        if duty_gaps:
            inspection["mandatory_duty_gaps"] = dict(duty_gaps)
        substantive = [key for key, answer in active.items() if answer.state != "no_preference"]
        leaders = eligible[:top_count]
        conditional = [key for key in substantive if any(
            record["evaluations"][key]["outcome"] == "conditional" for record in leaders)]
        if conditional:
            inspection["conditional_review_counts"] = self._conditional_review_counts(leaders, active, conditional)
        if conditional and len(conditional) == len(substantive) and all(
                record["evaluations"][key]["outcome"] == "conditional"
                for record in leaders for key in substantive):
            inspection["all_conditional_leaders"] = {
                "edition_count": top_count, "attribute_ids": sorted(substantive)}
        if top_count > 1:
            # A useful unanswered question can obscure a difference on a
            # mandatory term. Offer both paths without changing the ranking.
            if contrast and contrast["attribute_id"] not in active:
                review = self.tied_requirement(eligible[:top_count])
                if review:
                    inspection["conditional_requirement_comparison"] = review
            examples = contrast["examples"] if contrast else eligible[:2]
            inspection["tie_diagnosis"] = self._diagnose_tie(examples[0]["id"], examples[1]["id"],
                                                             eligible[:top_count], remaining={r["id"] for r in eligible})
        elif top_count == 1 and len(eligible) > 1:
            inspection["ranking_comparisons"] = [
                self._rank_comparison(eligible[0], other) for other in eligible[1:4]]
        if uncertain and top_count:
            check = next(self.conflict_checks(eligible), None)
            if check:
                inspection["first_conflict_check"] = check
            offer = next(self.grant_checks(eligible), None)
            if offer:
                inspection["first_grant_check"] = offer
                if pair := self.unresolved_grant_pair(eligible[:top_count]):
                    inspection["unresolved_grant_pair"] = pair
                if eligible[0]["tier"] in {"conditional", "unresolved"}:
                    periods = self.grant_period_examples(eligible[:top_count])
                    if periods:
                        inspection["grant_period_examples"] = periods
            review, inspection["open_findings"] = self._uncertainty_review(uncertain, active)
            if len(front_runners) == 1:
                inspection.update(leading_match=dict(front_runners[0]), uncertainty_review=review)
        return {
            **self._progress(records),
            **inspection,
            **({"tie_comparison": contrast} if contrast else {}),
            "status": status,
            "recommended": recommended,
            "unique": recommended is not None,
            "front_runners": front_runners,
            "best_supported": eligible[:10] if top_count else [],
            "top_evidence_tie_count": top_count,
            "top_evidence_ids": [row["id"] for row in eligible[:top_count]],
            "uncertain_alternatives_count": len(uncertain),
            "alternatives": [item for item in eligible
                             if recommended is None or item["id"] != recommended["id"]][:10],
            "conflicting_requirements": conflicts,
            "excluded_candidates": [item for item in records if item["tier"] == "excluded"]
            if not eligible else [],
            "revision_options": revision_options,
            "single_revision_suffices": bool(revision_options) if not eligible else None,
            "reconsideration": (
                "Review the effect of skipping one answer or consider custom generation."
                if revision_options else
                "Multiple mandatory requirements conflict with every candidate; review their combination or consider custom generation."
                if not eligible and conflicts else
                "No active license candidate is available for these requirements."
                if not eligible else None),
        }

    def to_dict(self):
        progress = self.progress()
        return {"knowledge_revision": self.snapshot.revision,
                "answers": progress["answers"],
                "inactive_answers": progress["inactive_answers"],
                "applicability_skips": progress["applicability_skips"],
                "history": list(self.history), "progress": progress}
