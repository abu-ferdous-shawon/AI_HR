"""Interpret one chat write request as a proposal. The model has no confirm API."""
import json
import re
import time

from pydantic import ValidationError

from app.agent.intent_router import normalize_write_verb, route_intent
from app.core.agent import AgentResult
from app.core.language import language_hint
from app.core.llm import get_llm
from app.core.llm.base import LLMError, LLMProvider, Message
from app.core.masking import TOKEN_RE, Vault
from app.auth.security import UserContext
from app.core.sites import current_site
from app.core.turn_trace import current_trace
from app.frappe_client.client import FrappeClient, FrappeError
from app.indexer.alias_resolver import fuzzy_aliases, named_targets, normalize, transposed_aliases
from app.indexer.sync import open_snapshot, search_metadata
from app.indexer.vector_store import read_json
from app.knowledge_packs.loader import active_packs
from app.mutations.record_form import RecordForm, describe_record_form
from app.mutations.service import (
    MutationFailure, MutationRequest, Operation, describe_mutation_fields, frappe_failure, load_mutation_schema,
    prepare_mutation, requires_create_name, validate_create_name, writable_doctype,
)

_VERBS: dict[Operation, str] = {
    "create": r"create|add|insert|make|apply (?:for )?(?:leave|pto)",
    "update": r"update|edit|change|set",
    "submit": r"submit",
    "cancel": r"cancel",
    "delete": r"delete|remove",
}
_TOOL = {
    "name": "propose_mutation",
    "description": "Prepare one change for review. Supply only values the user specified.",
    "parameters": MutationRequest.model_json_schema(),
    "json_schema": True,
}
_EXPLICIT_DOCTYPE = re.compile(r'\bDocType\s+"([^"\r\n]{1,140})"', re.I)
_QUOTED_NAME = re.compile(r'\b(?:named|called)\s+"([^"\r\n]+)"', re.I)
_CLARIFICATION = re.compile(r"(?:i\s+)?(?:didn[’']?t|don[’']?t|did not|do not) understand|what do you mean", re.I)
_TARGET_INTRO = re.compile(
    r"^(?:please\s+)?(?:(?:can|could|would) (?:you|u)\s+)?(?:"
    + "|".join(_VERBS.values())
    + r")\s+(?:(?:a|an|the|my|new|draft|submitted)\s+)*",
    re.I,
)
_FORM_DETAILS = re.compile(r"\b(?:with|for|named|called|using|where|dated|from)\b|[:=]", re.I)
_MY_PHONE_UPDATE = re.compile(
    r"(?:please\s+)?(?:update|change|set|edit)\s+my\s+"
    r"(?:phone|mobile|cell(?:\s+phone)?)(?:\s+number)?\s+to\s+"
    r"(?P<number>\+?\(?[0-9][0-9() \t-]*)[.!]?",
    re.I,
)


def _targets(question: str, *, read_context: bool = False) -> list[str]:
    explicit = _EXPLICIT_DOCTYPE.findall(question)
    if explicit:
        return sorted({name.strip() for name in explicit if name.strip()})

    site = current_site()
    packs = active_packs(site)
    known = set(site.write_doctypes)
    aliases = {}
    try:
        with open_snapshot(site, packs, require_embedding=False) as (path, manifest):
            known.update(manifest["schemas"])
            aliases = read_json(path / "alias_map.json")
    except (RuntimeError, OSError, ValueError):
        pass  # Explicit DocType names can still be verified directly in Frappe.

    text = f" {normalize(question)} "
    if read_context:
        # Consume the longest match at each position so "Task Type" does not
        # also count as "Task". A separate mention of "Task" still counts.
        names = {**aliases, **{normalize(name): [name] for name in known}}
        return sorted(set(named_targets(text.strip(), names)).intersection(known))

    # The object following the verb is the target. Later DocType names are often
    # linked fields, such as the Project on a Task or Job Opening on an applicant.
    cleaned = normalize_write_verb(question.strip())
    intro = _TARGET_INTRO.match(cleaned)
    if intro:
        subject = normalize(cleaned[intro.end():])
        best_exact = ""
        exact_targets = set()
        for names in (
            {normalize(name): [name] for name in known},
            aliases,
            {normalize(alias): targets if isinstance(targets, tuple) else (targets,)
             for pack in packs for alias, targets in pack.aliases.items()},
        ):
            prefixes = [term for term in names if subject == term or subject.startswith(term + " ")]
            if prefixes:
                candidate = max(prefixes, key=len)
                candidate_targets = set(names[candidate]) & known
                if candidate_targets and len(candidate) > len(best_exact):
                    best_exact, exact_targets = candidate, candidate_targets
        if len(best_exact.split()) < 2:
            longer = [alias for alias in aliases
                      if not best_exact or alias.startswith(best_exact + " ")]
            matches = {target for alias in fuzzy_aliases(subject, longer, prefix_only=True)
                       for target in aliases[alias] if target in known}
            if matches:
                return sorted(matches)
        if exact_targets:
            return sorted(exact_targets)
        single_words = {**aliases, **{normalize(name): [name] for name in known}}
        transposed = {target for alias in transposed_aliases(subject, single_words, prefix_only=True)
                      for target in single_words[alias] if target in known}
        if transposed:
            return sorted(transposed)

    matches = {target for target in known if f" {normalize(target)} " in text}
    if matches:
        return sorted(matches)
    for alias, targets in aliases.items():
        if f" {alias} " in text:
            matches.update(targets)
    for pack in packs:
        for alias, targets in pack.aliases.items():
            if f" {normalize(alias)} " in text:
                matches.update(targets if isinstance(targets, tuple) else (targets,))
    return sorted(matches.intersection(known))


def _literal_operation(question: str) -> Operation | None:
    question = normalize_write_verb(question)
    patterns = {name: re.search(rf"\b(?:{pattern})\b", question, re.IGNORECASE)
                for name, pattern in _VERBS.items()}
    matches = [(match.start(), name) for name, match in patterns.items() if match]
    return min(matches)[1] if matches else None


def explain_write_follow_up(question: str, history: list[Message]) -> str | None:
    if not _CLARIFICATION.fullmatch(question.strip(" !?.\\\t\r\n")):
        return None
    for message in reversed(history):
        if message.role != "user" or _CLARIFICATION.fullmatch(message.text.strip(" !?.\\\t\r\n")):
            continue
        if route_intent(message.text).kind != "erp_write":
            return None
        if "<RUN>" in message.text:
            return ("<RUN> is a placeholder. Replace it with a test label like 001 and resend your full request. "
                    "Then review the confirmation card before saving.")
        return ("For a create request, give the new record's name or title and field values. "
                "For a change to an existing record, give its exact Frappe ID. "
                "Resend the full request so I can prepare a confirmation card.")
    return None


def _field_suggestions(question: str, fields: list[dict]) -> list[str]:
    words = set(normalize(question).split())

    def relevance(field: dict) -> int:
        terms = normalize(f"{field['label'] or ''} {field['fieldname']}").split()
        return len(words.intersection(terms))

    ranked = sorted(fields, key=relevance, reverse=True)
    return [field["label"] or field["fieldname"] for field in ranked[:3]]


def _clarify_target(question: str, operation: Operation, targets: list[str], client: FrappeClient) -> str:
    if not targets:
        search_text = TOKEN_RE.sub("", Vault().mask_typed(question)).strip()
        try:
            hits = search_metadata(current_site(), "schema_index", search_text[:1500], 8)
        except (RuntimeError, OSError, ValueError):
            hits = []
        targets = list(dict.fromkeys(hit["key"] for hit in hits if hit["score"] > 0.20))

    options = []
    for name in targets:
        if not writable_doctype(name):
            continue
        try:
            types = load_mutation_schema(client, name, operation)
        except (FrappeError, MutationFailure):
            continue
        fields = _field_suggestions(question, describe_mutation_fields(name, operation, types))
        options.append(f"- **{name}**" + (f" ({', '.join(fields)})" if fields else ""))
        if len(options) == 3:
            break

    if not options:
        return ("Which kind of record do you want to change? "
                "Tell me the form name or where it appears in Frappe Desk.")

    prompt = "Which DocType did you mean?" if len(options) > 1 else "Did you mean this DocType?"
    return (prompt + "\n\n" + "\n".join(options)
            + "\n\nInclude the name and the details of the change in your next message.")


def _draft_result(question: str, answer: str, history: list[Message], vault: Vault,
                  *, proposal=None, form: RecordForm | None = None) -> AgentResult:
    return AgentResult(answer, [
        *history, Message("user", vault.mask_typed(question)), Message("assistant", answer),
    ], vault=vault, mutation=proposal, record_form=form)


def plan_mutation(question: str, user: UserContext, client: FrappeClient, history: list[Message],
                  vault: Vault, llm: LLMProvider | None, *, guided_create: bool = False,
                  guided_update: bool = False) -> AgentResult:
    phone_update = _MY_PHONE_UPDATE.fullmatch(question.strip().removesuffix("\\").rstrip())
    operation = _literal_operation(question)
    targets = ["Employee"] if phone_update else _targets(question)
    form_requested = (guided_create and operation == "create") or (guided_update and operation == "update")
    subject = ""
    has_form_details = False
    if form_requested:
        command = normalize_write_verb(question.strip(" \t\r\n\\.!"))
        intro = _TARGET_INTRO.match(command)
        if intro:
            subject = command[intro.end():]
        explicit = _EXPLICIT_DOCTYPE.search(command)
        remaining = command[explicit.end():] if explicit else subject or command
        has_form_details = bool(_FORM_DETAILS.search(remaining))
        if len(targets) == 1:
            has_form_details |= bool(normalize(remaining) and explicit) or normalize(subject).startswith(
                normalize(targets[0]) + " ",
            )
        candidate = subject.strip('"').strip()
        if (not targets and candidate and normalize(candidate) not in {"record", "doc type", "doctype", "document"}
                and not has_form_details and len(candidate) <= 140):
            targets = [candidate]
    used_context = False
    if operation == "update" and not targets:
        previous = next((message.text for message in reversed(history) if message.role == "user"), "")
        if previous and route_intent(previous).kind == "erp_read":
            targets = _targets(previous, read_context=True)
            used_context = len(targets) == 1
    trace = current_trace()
    if trace:
        trace.matched_doctypes = targets
        trace.follow_up = used_context
    if operation is None or len(targets) != 1:
        if trace:
            trace.error("proposal", "invalid_target")
        answer = (_clarify_target(question, operation, targets, client) if operation else
                  "Which action do you want to take: create, update, submit, cancel, or delete?")
        return _draft_result(question, answer, history, vault)
    doctype = targets[0]
    form = None
    started = time.monotonic()
    outcome, status = None, None
    try:
        if phone_update:
            request = MutationRequest(
                operation="update", doctype=doctype, name=user.employee_id,
                payload={"cell_number": phone_update["number"].strip()},
            )
            if form_requested:
                types = load_mutation_schema(client, doctype, "update")
                describe_record_form(user, doctype, types, "update")
                return _form_result(question, history, vault, RecordForm(
                    doctype=doctype, operation="update", name=request.name, payload=request.payload,
                ))
            prepared = prepare_mutation(client, user, request)
        else:
            # Keep proposal placeholders scoped to the current request.
            planning_vault = Vault()
            masked = planning_vault.mask_typed(question)
            types = load_mutation_schema(client, doctype, operation)
            if form_requested:
                form_fields = describe_record_form(user, doctype, types, operation)["fields"]
                form = RecordForm(doctype=doctype, operation=operation)
                if operation == "update":
                    form.name, has_form_details = _update_form_target(subject, doctype, has_form_details)
                if not has_form_details:
                    return _form_result(question, history, vault, form)
            manual_name = operation == "create" and requires_create_name(types[doctype])
            name_match = _QUOTED_NAME.search(question) if manual_name else None
            quoted_name = name_match[1].strip() if name_match else None
            if name_match:
                validate_create_name(quoted_name, doctype)
            naming = (
                "Frappe requires a user-chosen name for this DocType. Put it in the top-level name parameter. "
                if manual_name else
                "For create, leave the top-level name parameter empty. Put a requested title in an editable "
                "field such as subject or applicant_name. "
            )
            schema = describe_mutation_fields(doctype, operation, types)
            guidance = (
                f"You can prepare one {operation} proposal for {doctype} using propose_mutation. "
                "When the request supplies the necessary data, call that tool. The user's latest message is the only "
                "source for record IDs and field values. Keep placeholders exactly as written. "
                "For an existing record require its exact ID. " + naming +
                "Use the available fields below. "
                "Ask for missing inputs using a question. If the intended field is unclear, "
                "offer relevant field labels from the schema and ask which one to change. "
                "A proposal never changes Frappe. "
                f"Field schema data: {json.dumps(schema, ensure_ascii=False)}\n{language_hint(question)}"
            )
            if form:
                guidance += "\nThe form handles missing inputs. Call the tool with any field values explicitly provided, even if incomplete."
            reply = (llm or get_llm()).generate(guidance, [Message("user", masked)], [_TOOL])
            if not reply.tool_calls:
                if form:
                    return _form_result(question, history, vault, form)
                question_for_user = reply.text.strip()
                fields = _field_suggestions(question, schema)
                if question_for_user.endswith("?") and "\n" not in question_for_user:
                    answer = question_for_user
                elif fields:
                    answer = f"Which field on {doctype} should I use ({', '.join(fields)})?"
                elif operation == "create":
                    answer = f"What details should I use to create the {doctype} record?"
                else:
                    answer = f"Which {doctype} record should I use? Please include its record ID."
                return _draft_result(question, answer, history, vault)
            if len(reply.tool_calls) != 1 or reply.tool_calls[0].name != _TOOL["name"]:
                raise MutationFailure(422, "Request one record change at a time.")
            # Reinsert values the caller typed after inference. The confirmation card shows the exact result.
            proposal = _restore(reply.tool_calls[0].args, planning_vault)
            if quoted_name is not None:
                proposal["name"] = quoted_name
            request = MutationRequest.model_validate(proposal)
            if request.operation != operation or request.doctype != doctype:
                raise MutationFailure(422, "The proposed operation or DocType did not match the request. Please restate it.")
            if request.name is not None and not re.search(
                rf"(?<![\w.-]){re.escape(request.name)}(?![\w-]|\.\w)", question,
            ):
                raise MutationFailure(422, "Include the exact record ID in your request.")
            if form:
                if operation == "update":
                    form.name = request.name or form.name
                elif manual_name:
                    form.name = request.name
                form.payload = _form_values(form_fields, request.payload)
                return _form_result(question, history, vault, form)
            prepared = prepare_mutation(client, user, request, types)
        outcome = "ok"
    except ValidationError:
        outcome, status = "invalid", 422
        if form:
            return _form_result(question, history, vault, form)
        return _draft_result(question, "The proposal was invalid. Check the record ID and field values.", history, vault)
    except LLMError:
        if form:
            return _form_result(question, history, vault, form)
        raise
    except FrappeError as exc:
        failure = frappe_failure(exc)
        status = failure.status
        outcome = "denied" if status == 403 else "failed"
        return _draft_result(question, str(failure), history, vault)
    except MutationFailure as exc:
        status = exc.status
        outcome = "denied" if status == 403 else "invalid"
        if form and status == 422:
            return _form_result(question, history, vault, form)
        return _draft_result(question, str(exc), history, vault)
    finally:
        if trace and outcome:
            trace.record_tool("propose_mutation", {"doctype": doctype, "operation": operation}, outcome,
                              round((time.monotonic() - started) * 1000, 2), status=status)
    answer = f"Review the proposed change below. Click Confirm {operation} to apply it or Discard to dismiss it."
    return _draft_result(question, answer, history, vault, proposal=prepared)


def _form_result(question: str, history: list[Message], vault: Vault, form: RecordForm) -> AgentResult:
    if form.operation == "update":
        answer = (f"Review the current {form.doctype} fields and edit the values you want to change." if form.name else
                  f"Choose a draft {form.doctype} to load its current fields.")
    else:
        answer = f"Fill in the {form.doctype} form and review the record before creating it."
    return _draft_result(question, answer, history, vault, form=form)


def _update_form_target(subject: str, doctype: str, has_details: bool) -> tuple[str | None, bool]:
    explicit = _EXPLICIT_DOCTYPE.match(subject)
    prefix = explicit or re.match(re.escape(doctype) + r"(?=\s|$)", subject, re.I)
    if not prefix:
        first_word = re.match(r"\S+", subject)
        if first_word and transposed_aliases(normalize(first_word[0]), {normalize(doctype)}):
            prefix = first_word
    if not prefix:
        return None, has_details
    rest = re.sub(r"^(?:with\s+(?:id|name)|id|record)\s+", "", subject[prefix.end():].strip(), flags=re.I)
    if not rest:
        return None, False
    candidate = re.match(r'(?:"([^"]{1,140})"|([A-Za-z0-9_][A-Za-z0-9_.:-]{0,139}))(?=\s|$)', rest)
    if not candidate or candidate[0].casefold() in {"and", "with", "set", "change", "for", "to"}:
        return None, True
    return candidate[1] or candidate[2], bool(rest[candidate.end():].strip())


def _form_values(fields: list[dict], payload: dict) -> dict:
    result = {}
    for field in fields:
        name = field["fieldname"]
        if name not in payload:
            continue
        value = payload[name]
        if "child_fields" in field and isinstance(value, list):
            result[name] = [_form_values(field["child_fields"], row) for row in value]
        elif "child_fields" not in field and not isinstance(value, list):
            result[name] = value
    return result


def _restore(value, vault: Vault):
    if isinstance(value, str):
        if vault.unknown_placeholders(value):
            raise MutationFailure(422, "A proposed value could not be matched to your message.")
        return vault.unmask(value)
    if isinstance(value, list):
        return [_restore(item, vault) for item in value]
    if isinstance(value, dict):
        return {key: _restore(item, vault) for key, item in value.items()}
    return value
