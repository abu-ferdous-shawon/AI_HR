import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import main
from app.agent import mutation_planner
from app.auth.credentials import Credentials, extract_credentials, use_credentials, current_holder
from app.auth.security import UserContext
from app.core import sites
from app.core.llm.base import LLMResponse, ToolCall
from app.core.llm.gemini import GeminiProvider
from app.frappe_client.client import FrappeClient, FrappeError
from app.mutations import confirmation
from app.mutations.confirmation import Binding, ConfirmationStore
from app.mutations.service import MutationFailure, MutationRequest, prepare_mutation

USER = UserContext("worker@example.com", "EMP-1")
CREDS = Credentials(authorization="token worker:test")
STAMP = "2026-11-22 10:00:00.000000"


class FakeFrappe:
    def __init__(self):
        self.acts_as_user = True
        self.session = SimpleNamespace(close=lambda: None)
        self.allow = True
        self.writes = []
        self.failure = None
        self.doc = {"name": "TASK-1", "modified": STAMP, "docstatus": 0, "description": "Before"}

    def has_document_permission(self, doctype, permission, name=None):
        return self.allow

    def get_meta(self, doctype):
        return [{"name": doctype, "is_submittable": int(doctype == "Test Transaction"), "fields": [
            {"fieldname": "description", "fieldtype": "Text Editor", "reqd": 1},
            {"fieldname": "priority", "fieldtype": "Select", "options": "Low\nHigh"},
            {"fieldname": "company", "fieldtype": "Link", "options": "Company"},
            {"fieldname": "posting_date", "fieldtype": "Date"},
            {"fieldname": "api_secret", "fieldtype": "Data"},
            {"fieldname": "docstatus", "fieldtype": "Int"},
            *([{"fieldname": "cell_number", "fieldtype": "Data"}] if doctype == "Employee" else []),
        ]}]

    def get_doc(self, doctype, name):
        return deepcopy(self.doc)

    def get_list(self, doctype, fields, filters, limit):
        assert doctype == "Company" and fields == ["name"] and limit == 1
        return [{"name": "Allowed Co"}] if filters["name"] == "Allowed Co" else []

    def _record(self, method, doctype, name, payload, modified=None):
        self.writes.append((method, doctype, name, payload, modified))
        if self.failure:
            raise self.failure
        return {"name": name or "NEW-1"}

    def create_document(self, doctype, payload):
        return self._record("POST", doctype, None, payload)

    def update_document(self, doctype, name, payload, *, modified):
        return self._record("PUT", doctype, name, payload, modified)

    def delete_document(self, doctype, name):
        self._record("DELETE", doctype, name, None)


@pytest.fixture
def site(monkeypatch, request):
    write_doctypes = getattr(request, "param", ["ToDo", "Test Transaction"])
    site = sites.get_default_site().model_copy(update={"write_doctypes": write_doctypes})
    monkeypatch.setattr(sites, "_loaded", lambda: ({site.name: site}, site.name))
    monkeypatch.setattr(main.settings, "frappe_auth_mode", "user_session")
    store = ConfirmationStore()
    monkeypatch.setattr(main, "confirmations", store)
    monkeypatch.setattr(confirmation, "confirmations", store)
    client = FakeFrappe()

    def as_user():
        assert current_holder().credentials == CREDS
        current_holder().client = client
        return client

    monkeypatch.setattr(main, "get_frappe_client", as_user)
    from app.agent import orchestrator
    monkeypatch.setattr(orchestrator, "get_frappe_client", as_user)
    return client


def _request():
    return Request({"type": "http", "headers": [], "client": ("127.0.0.1", 12345)})


def _propose(monkeypatch, operation, doctype, name=None, *, target=None, **payload):
    arguments = {"operation": operation, "doctype": doctype, "name": name, "payload": payload}

    class Model:
        def generate(self, prompt, messages, tools):
            assert [spec["name"] for spec in tools] == ["propose_mutation"]
            assert "api_secret" not in prompt
            GeminiProvider._to_tools(tools)
            return LLMResponse(tool_calls=[ToolCall("propose_mutation", arguments)])

    monkeypatch.setattr(mutation_planner, "get_llm", lambda: Model())
    text = f"{operation} {target or doctype}" + (f" {name}" if name else "")
    response = main.chat(_request(), main.ChatRequest(message=text, conversation_id="mutation_1"), USER, CREDS)
    assert response.confirmation is not None
    assert response.confirmation.token not in response.answer
    assert response.confirmation.token not in repr(main._store)
    return response.confirmation


def _decision(card, decision="confirm", conversation_id="mutation_1"):
    return main.MutationDecision(token=card.token, conversation_id=conversation_id, decision=decision)


@pytest.mark.parametrize(("operation", "doctype", "status", "method", "payload", "expected"), [
    ("create", "ToDo", 0, "POST", {"description": "After"}, {"description": "After"}),
    ("update", "ToDo", 0, "PUT", {"description": "After"}, {"description": "After"}),
    ("submit", "Test Transaction", 0, "PUT", {}, {"docstatus": 1}),
    ("cancel", "Test Transaction", 1, "PUT", {}, {"docstatus": 2}),
    ("delete", "ToDo", 0, "DELETE", {}, None),
])
def test_chat_proposes_and_the_confirmation_endpoint_writes_once(
    site, monkeypatch, operation, doctype, status, method, payload, expected,
):
    site.doc["docstatus"] = status
    name = None if operation == "create" else "TASK-1"
    card = _propose(monkeypatch, operation, doctype, name, **payload)
    assert site.writes == []
    assert card.operation == operation and card.document_name == name
    assert {change.field: change.after for change in card.changes} == (expected or {})
    if operation == "update":
        assert card.changes[0].before == "Before"

    response = main.confirm_change(_decision(card), USER, CREDS)
    assert response.state == "executed" and response.operation == operation
    assert site.writes == [(method, doctype, name, expected, STAMP if method == "PUT" else None)]
    with pytest.raises(HTTPException) as repeated:
        main.confirm_change(_decision(card), USER, CREDS)
    assert repeated.value.status_code == 409
    assert len(site.writes) == 1


@pytest.mark.parametrize("site", [[]], indirect=True)
def test_create_uses_live_frappe_permissions_without_a_doctype_list(site, monkeypatch):
    card = _propose(monkeypatch, "create", "Custom Employee Request",
                    target='DocType "Custom Employee Request"', description="New")
    assert site.writes == []
    response = main.confirm_change(_decision(card), USER, CREDS)
    assert response.state == "executed"
    assert site.writes == [("POST", "Custom Employee Request", None, {"description": "New"}, None)]


@pytest.mark.parametrize("site", [["Purchase Order", "ToDo", "Custom Request"]], indirect=True)
@pytest.mark.parametrize(("command", "doctype"), [
    ("Create a purchase order\\", "Purchase Order"),
    ("Create a ToDo.", "ToDo"),
    ('Create DocType "Custom Request"', "Custom Request"),
])
def test_short_create_commands_open_the_form_without_the_model(site, monkeypatch, command, doctype):
    def unexpected_model(*args, **kwargs):
        pytest.fail("Opening the form should skip model-based field suggestions")

    monkeypatch.setattr(mutation_planner, "get_llm", unexpected_model)
    response = main.chat(_request(), main.ChatRequest(message=command, guided_create=True), USER, CREDS)
    assert response.form.doctype == doctype
    assert response.confirmation is None and site.writes == []
    follow_up = main.chat(
        _request(), main.ChatRequest(message="use it\\", guided_create=True,
                                     conversation_id=response.conversation_id), USER, CREDS,
    )
    assert follow_up.form.doctype == doctype and follow_up.conversation_id == response.conversation_id
    assert site.writes == []


def test_use_it_without_a_create_form_follows_normal_chat(site, monkeypatch):
    from app.core.agent import AgentResult

    monkeypatch.setattr(main, "run_agent", lambda *args, **kwargs: AgentResult("Normal conversation", []))
    response = main.chat(_request(), main.ChatRequest(message="use it", guided_create=True), USER, CREDS)
    assert response.answer == "Normal conversation" and response.form is None


@pytest.mark.parametrize("site", [["Quotation"]], indirect=True)
@pytest.mark.parametrize(("command", "operation", "name", "permission"), [
    ("create qoutation\\", "create", None, "create"),
    ("update qoutation\\", "update", None, "read"),
    ("update qoutation SAL-QTN-2026-00001", "update", "SAL-QTN-2026-00001", "read"),
])
def test_guided_quotation_typo_checks_the_actual_doctype(site, monkeypatch, command, operation, name, permission):
    checks = []

    def allowed(doctype, action, name=None):
        checks.append((doctype, action, name))
        return doctype == "Quotation"

    def unexpected_model():
        pytest.fail("Resolving this typo should skip the model")

    monkeypatch.setattr(site, "has_document_permission", allowed)
    monkeypatch.setattr(mutation_planner, "get_llm", unexpected_model)
    response = main.chat(_request(), main.ChatRequest(message=command, guided_forms=True), USER, CREDS)
    assert (response.form.doctype, response.form.operation, response.form.name) == ("Quotation", operation, name)
    assert checks == [("Quotation", permission, None)]
    assert site.writes == []


@pytest.mark.parametrize("site", [["Custom Request"]], indirect=True)
def test_guided_create_respects_site_doctype_policy(site):
    response = main.chat(_request(), main.ChatRequest(
        message='Create DocType "User"', guided_create=True,
    ), USER, CREDS)
    assert response.form is None and response.confirmation is None
    assert "unavailable" in response.answer and site.writes == []


@pytest.mark.parametrize("site", [["Custom Request"]], indirect=True)
def test_guided_custom_record_prefills_editable_fields_and_saves_only_after_confirmation(site, monkeypatch):
    def get_meta(doctype):
        return [{"name": doctype, "autoname": "prompt", "fields": [
            {"fieldname": "description", "fieldtype": "Data", "reqd": 1},
            {"fieldname": "server_only", "fieldtype": "Data", "read_only": 1},
        ]}]

    class Model:
        def generate(self, prompt, messages, tools):
            return LLMResponse(tool_calls=[ToolCall("propose_mutation", {
                "operation": "create", "doctype": "Custom Request", "name": "Example",
                "payload": {"description": "Office supplies", "server_only": "Do not use"},
            })])

    monkeypatch.setattr(site, "get_meta", get_meta)
    monkeypatch.setattr(mutation_planner, "get_llm", lambda: Model())
    response = main.chat(_request(), main.ChatRequest(
        message='Create DocType "Custom Request" named "Example" with description "Office supplies"',
        guided_create=True,
    ), USER, CREDS)
    assert response.form.doctype == "Custom Request"
    assert response.form.name == "Example"
    assert response.form.payload == {"description": "Office supplies"}
    assert main.create_record_schema("Custom Request", USER, CREDS)["requires_name"]
    assert response.confirmation is None

    proposal = main.propose_record_creation(main.CreateRecordProposal(
        doctype=response.form.doctype, name=response.form.name,
        payload=response.form.payload, conversation_id=response.conversation_id,
    ), USER, CREDS)
    assert site.writes == []
    decision = _decision(proposal["confirmation"], conversation_id=response.conversation_id)
    assert main.confirm_change(decision, USER, CREDS).document_name == "NEW-1"
    assert site.writes == [("POST", "Custom Request", None, {
        "name": "Example", "description": "Office supplies",
    }, None)]


@pytest.mark.parametrize("site", [["Purchase Order"]], indirect=True)
def test_create_form_scopes_link_choices_and_requires_confirmation(site, monkeypatch):
    def link(name, target):
        return {"fieldname": name, "fieldtype": "Link", "options": target, "reqd": 1}

    monkeypatch.setattr(site, "get_meta", lambda _: [
        {"name": "Purchase Order", "fields": [
            link("supplier", "Supplier"), link("company", "Company"),
            {"fieldname": "items", "fieldtype": "Table", "options": "Purchase Order Item", "reqd": 1},
        ]},
        {"name": "Purchase Order Item", "istable": 1, "fields": [
            link("item_code", "Item"), link("warehouse", "Warehouse"),
            {"fieldname": "qty", "fieldtype": "Float", "reqd": 1},
        ]},
        {"name": "Warehouse", "title_field": "warehouse_name"},
    ])
    records = {"Supplier": "Supplier 1", "Company": "ALibaba", "Item": "PHONE",
               "Warehouse": "Stores - STK"}

    def get_list(doctype, fields, filters, limit, **kwargs):
        assert current_holder().credentials == CREDS
        if limit == 1:
            return [{"name": records[doctype]}] if filters["name"] == records[doctype] else []
        assert doctype == "Warehouse"
        assert filters == {"company": "ALibaba", "is_group": 0}
        assert kwargs["or_filters"] == [["name", "like", "%Stores%"], ["warehouse_name", "like", "%Stores%"]]
        return [{"name": records[doctype], "warehouse_name": "Stores"}]

    monkeypatch.setattr(site, "get_list", get_list)
    assert {field["fieldname"] for field in main.create_record_schema("Purchase Order", USER, CREDS)["fields"]} == {
        "supplier", "company", "items",
    }
    with pytest.raises(HTTPException) as denied:
        main.create_record_choices("Purchase Order", "items.warehouse", "Stores", "ALibaba", USER, None, 0)
    assert denied.value.status_code == 403
    assert main.create_record_choices("Purchase Order", "items.warehouse", "Stores", "ALibaba", USER, CREDS, 0) == {
        "choices": [{"value": "Stores - STK", "label": "Stores"}],
    }

    payload = {"company": "ALibaba", "supplier": "Supplier 1",
               "items": [{"item_code": "PHONE", "warehouse": "Stores-STK", "qty": 2}]}
    conversation_id = "purchase_test"
    with pytest.raises(HTTPException) as invalid:
        main.propose_record_creation(main.CreateRecordProposal(doctype="Purchase Order", conversation_id=conversation_id,
                                                               payload=payload), USER, CREDS)
    assert invalid.value.status_code == 422 and "warehouse" in invalid.value.detail
    payload["items"][0]["warehouse"] = "Stores - STK"
    proposal = main.propose_record_creation(
        main.CreateRecordProposal(doctype="Purchase Order", conversation_id=conversation_id, payload=payload), USER, CREDS,
    )
    assert site.writes == []
    result = main.confirm_change(_decision(proposal["confirmation"], conversation_id=conversation_id), USER, CREDS)
    assert result.document_name == "NEW-1"
    assert site.writes == [("POST", "Purchase Order", None, payload, None)]


@pytest.mark.parametrize("site", [["Quotation"]], indirect=True)
def test_select_only_link_choices_work_for_review_and_confirmation(site, monkeypatch):
    def get_meta(doctype):
        if doctype == "Price List":
            return [{"name": doctype}]
        return [{"name": doctype, "fields": [
            {"fieldname": "selling_price_list", "label": "Price List",
             "fieldtype": "Link", "options": "Price List", "reqd": 1},
        ]}]

    def get_list(doctype, fields, filters, limit, **kwargs):
        assert doctype == "Price List"
        raise FrappeError(403, "Cannot read the Price List resource")

    checks = []

    def search_link(doctype, text, *, reference_doctype, fieldname, filters, start=0, limit=20):
        assert current_holder().credentials == CREDS
        assert (doctype, reference_doctype, fieldname) == ("Price List", "Quotation", "selling_price_list")
        checks.append(filters)
        return [{"value": "Standard Selling", "label": "Standard Selling"}]

    monkeypatch.setattr(site, "get_meta", get_meta)
    monkeypatch.setattr(site, "get_list", get_list)
    monkeypatch.setattr(site, "search_link", search_link, raising=False)
    choices = main.create_record_choices("Quotation", "selling_price_list", "Standard", None, USER, CREDS, 0)
    assert choices == {"choices": [{"value": "Standard Selling", "label": "Standard Selling"}]}

    request = main.CreateRecordProposal(doctype="Quotation", payload={"selling_price_list": "Hidden"})
    with pytest.raises(HTTPException) as error:
        main.propose_record_creation(request, USER, CREDS)
    assert error.value.status_code == 422 and site.writes == []

    body = request.model_copy(update={"payload": {"selling_price_list": "Standard Selling"}})
    proposal = main.propose_record_creation(body, USER, CREDS)
    assert site.writes == []
    decision = _decision(proposal["confirmation"], conversation_id=proposal["conversation_id"])
    assert main.confirm_change(decision, USER, CREDS).state == "executed"
    assert checks == [{}, {"name": "Hidden"}, {"name": "Standard Selling"}, {"name": "Standard Selling"}]


@pytest.mark.parametrize("site", [["Purchase Order"]], indirect=True)
def test_guided_update_loads_draft_values_and_checks_the_reviewed_version(site, monkeypatch):
    name = "PUR-ORD-2026-00001"
    site.doc.update(name=name, supplier_confirmation="QA1", server_only="private", items=[])
    monkeypatch.setattr(site, "get_meta", lambda doctype: [{"name": doctype, "fields": [
        {"fieldname": "supplier_confirmation", "fieldtype": "Data"},
        {"fieldname": "server_only", "fieldtype": "Data", "read_only": 1},
        {"fieldname": "items", "fieldtype": "Table", "options": "Purchase Order Item"},
    ]}])

    class Model:
        def generate(self, prompt, messages, tools):
            return LLMResponse(tool_calls=[ToolCall("propose_mutation", {
                "operation": "update", "doctype": "Purchase Order", "name": name,
                "payload": {"supplier_confirmation": "QA2"},
            })])

    monkeypatch.setattr(mutation_planner, "get_llm", lambda: Model())
    message = f'Update draft Purchase Order {name} and set the supplier confirmation to "QA2".\\'
    response = main.chat(_request(), main.ChatRequest(message=message, guided_forms=True), USER, CREDS)
    assert response.form.operation == "update" and response.form.name == name
    assert response.form.payload == {"supplier_confirmation": "QA2"}
    assert response.confirmation is None and site.writes == []

    schema = main.create_record_schema("Purchase Order", USER, CREDS, "update", name)
    assert schema["values"] == {"supplier_confirmation": "QA1"}
    assert schema["modified"] == STAMP
    body = main.CreateRecordProposal(doctype="Purchase Order", name=name, operation="update",
                                     conversation_id=response.conversation_id, modified="stale",
                                     payload=response.form.payload)
    with pytest.raises(HTTPException) as conflict:
        main.propose_record_creation(body, USER, CREDS)
    assert conflict.value.status_code == 409 and site.writes == []

    proposal = main.propose_record_creation(body.model_copy(update={"modified": STAMP}), USER, CREDS)
    assert site.writes == []
    card = proposal["confirmation"]
    assert [(change.before, change.after) for change in card.changes] == [("QA1", "QA2")]
    result = main.confirm_change(_decision(card, conversation_id=response.conversation_id), USER, CREDS)
    assert result.state == "executed"
    assert site.writes == [("PUT", "Purchase Order", name, {"supplier_confirmation": "QA2"}, STAMP)]

    site.doc["docstatus"] = 1
    with pytest.raises(HTTPException) as submitted:
        main.create_record_schema("Purchase Order", USER, CREDS, "update", name)
    assert submitted.value.status_code == 422 and "submitted" in submitted.value.detail


@pytest.mark.parametrize("site", [["ToDo"]], indirect=True)
def test_update_without_an_id_offers_drafts_without_the_model(site, monkeypatch):
    def unexpected_model(*args, **kwargs):
        pytest.fail("Opening the draft selector should skip the model")

    def get_list(doctype, fields, filters, limit, **kwargs):
        assert doctype == "ToDo" and filters == {"docstatus": 0}
        assert kwargs["or_filters"] == [["name", "like", "%TODO%"]]
        return [{"name": "TODO-1"}]

    monkeypatch.setattr(mutation_planner, "get_llm", unexpected_model)
    monkeypatch.setattr(site, "get_list", get_list)
    response = main.chat(_request(), main.ChatRequest(message="Update a ToDo", guided_forms=True), USER, CREDS)
    assert response.form.operation == "update" and response.form.name is None
    assert main.update_record_choices("ToDo", "TODO", 0, USER, CREDS) == {
        "choices": [{"value": "TODO-1", "label": "TODO-1"}],
    }


@pytest.mark.parametrize("site", [[]], indirect=True)
@pytest.mark.parametrize("allowed", [True, False])
def test_update_my_phone_uses_the_linked_employee_and_frappe_permission(site, monkeypatch, allowed):
    def has_permission(doctype, permission, name=None):
        assert doctype == "Employee"
        if permission == "write":
            assert name == USER.employee_id
            return allowed
        assert permission == "read"
        return True

    def unexpected_model():
        pytest.fail("A self-service phone update does not need the model")

    monkeypatch.setattr(site, "has_document_permission", has_permission)
    monkeypatch.setattr(mutation_planner, "get_llm", unexpected_model)
    site.doc.update(name=USER.employee_id, cell_number="01700000000")
    number = "01800000001"
    request = main.ChatRequest(message=f"update my phone number to {number}\\",
                               conversation_id="mutation_1")
    response = main.chat(_request(), request, USER, CREDS)
    assert site.writes == []
    if allowed:
        card = response.confirmation
        assert card.doctype == "Employee" and card.document_name == USER.employee_id
        assert [(change.field, change.after) for change in card.changes] == [("cell_number", number)]
        assert main.confirm_change(_decision(card), USER, CREDS).state == "executed"
        assert site.writes == [("PUT", "Employee", USER.employee_id, {"cell_number": number}, STAMP)]
    else:
        assert response.confirmation is None
        assert "Frappe denied permission" in response.answer


@pytest.mark.parametrize("site", [[]], indirect=True)
def test_indexed_update_checks_the_signed_in_users_record_permission(site, monkeypatch, tmp_path):
    (tmp_path / "alias_map.json").write_text("{}", encoding="utf-8")

    @contextmanager
    def snapshot(_site, _packs, *, require_embedding):
        assert not require_embedding
        yield tmp_path, {"schemas": {"Custom Request": {}}}

    monkeypatch.setattr(mutation_planner, "open_snapshot", snapshot)
    checks = []

    def has_permission(doctype, permission, name=None):
        checks.append((doctype, permission, name))
        return permission == "read"

    monkeypatch.setattr(site, "has_document_permission", has_permission)
    reply = LLMResponse(tool_calls=[ToolCall("propose_mutation", {
        "operation": "update", "doctype": "Custom Request", "name": "TASK-1",
        "payload": {"description": "Changed"},
    })])
    monkeypatch.setattr(mutation_planner, "get_llm", lambda: SimpleNamespace(generate=lambda *args: reply))
    response = main.chat(_request(), main.ChatRequest(message="Update Custom Request TASK-1"), USER, CREDS)
    assert response.confirmation is None
    assert "Frappe denied permission" in response.answer
    assert checks == [("Custom Request", "read", None), ("Custom Request", "write", "TASK-1")]
    assert site.writes == []


@pytest.mark.parametrize("site", [[]], indirect=True)
def test_unclear_write_suggests_similar_doctypes_and_relevant_fields(site, monkeypatch, tmp_path):
    monkeypatch.setattr(mutation_planner, "open_snapshot",
                        lambda *args, **kwargs: nullcontext((tmp_path, {"schemas": {}})))
    (tmp_path / "alias_map.json").write_text("{}", encoding="utf-8")

    def search(config, tier, query, limit):
        assert tier == "schema_index"
        assert "priority" in query and "01800000001" not in query
        return [
            {"key": "ToDo", "score": 0.8},
            {"key": "Private Record", "score": 0.7},
            {"key": "User", "score": 0.6},
            {"key": "Task", "score": 0.5},
            {"key": "Unrelated Record", "score": 0.1},
        ]

    def has_permission(doctype, permission, name=None):
        assert permission == "read" and name is None
        return doctype != "Private Record"

    monkeypatch.setattr(mutation_planner, "search_metadata", search)
    monkeypatch.setattr(site, "has_document_permission", has_permission)
    body = main.ChatRequest(message="Update the priority of my work item for 01800000001")
    response = main.chat(_request(), body, USER, CREDS)
    assert response.confirmation is None
    assert "Which DocType did you mean?" in response.answer
    assert "**ToDo** (priority," in response.answer and "**Task** (priority," in response.answer
    assert all(name not in response.answer for name in ("Private Record", "User", "Unrelated Record", "api_secret"))
    assert site.writes == []


@pytest.mark.parametrize("site", [[]], indirect=True)
@pytest.mark.parametrize(("question", "doctype", "operation", "name", "payload"), [
    ('Create a Task named "QA team handoff" in project TEST-PROJ, with priority High.',
     "Task", "create", None, {"subject": "QA team handoff", "project": "TEST-PROJ", "priority": "High"}),
    ("Update Task TASK-1 and change the priority to High.",
     "Task", "update", "TASK-1", {"priority": "High"}),
    ("can u upadte task tpye TASK-1, description should say After",
     "Task Type", "update", "TASK-1", {"description": "After"}),
    ('Create a Job Applicant named "QA Applicant" with email qa@example.com, job opening TEST-JOB, and status Open.',
     "Job Applicant", "create", None, {"applicant_name": "QA Applicant", "email_id": "qa@example.com",
                                     "job_title": "TEST-JOB", "status": "Open"}),
    ("Update Job Applicant JOB-1 to Shortlisted.",
     "Job Applicant", "update", "JOB-1", {"status": "Shortlisted"}),
])
def test_erp_writes_use_the_requested_doctype_with_linked_records(
    site, monkeypatch, tmp_path, question, doctype, operation, name, payload,
):
    catalog = {"schemas": dict.fromkeys(("Task", "Task Type", "Project", "Job Applicant", "Job Opening"))}
    aliases = {name.lower(): [name] for name in catalog["schemas"]}
    (tmp_path / "alias_map.json").write_text(json.dumps(aliases), encoding="utf-8")

    def snapshot(*args, require_embedding):
        assert not require_embedding
        return nullcontext((tmp_path, catalog))

    monkeypatch.setattr(mutation_planner, "open_snapshot", snapshot)
    monkeypatch.setattr(site, "get_meta", lambda target: [{
        "name": target,
        "fields": [{"fieldname": key, "fieldtype": "Data"} for key in payload],
    }])
    site.doc["name"] = name

    def plan(system, messages, tools):
        assert f"{operation} proposal for {doctype}" in system
        assert [t["name"] for t in tools] == ["propose_mutation"]
        requested = {key: value for key, value in payload.items()}
        if "email_id" in requested:
            assert "qa@example.com" not in messages[0].text
            requested["email_id"] = messages[0].text.split("with email ", 1)[1].split(",", 1)[0]
        return LLMResponse(tool_calls=[ToolCall("propose_mutation", {
            "doctype": doctype, "operation": operation, "name": name, "payload": requested,
        })])

    monkeypatch.setattr(mutation_planner, "get_llm", lambda: SimpleNamespace(generate=plan))
    response = main.chat(_request(), main.ChatRequest(message=question), USER, CREDS)
    card = response.confirmation
    assert card is not None and card.doctype == doctype and card.operation == operation
    assert {change.field: change.after for change in card.changes} == payload
    assert site.writes == []
    decision = _decision(card, conversation_id=response.conversation_id)
    assert main.confirm_change(decision, USER, CREDS).state == "executed"
    assert site.writes[0][1:4] == (doctype, name, payload)


@pytest.mark.parametrize("site", [["Task Type"]], indirect=True)
def test_named_task_type_requires_a_real_label_and_keeps_the_proposal_context(site, monkeypatch):
    monkeypatch.setattr(site, "get_meta", lambda target: [{
        "name": target, "autoname": "Prompt",
        "fields": [{"fieldname": "description", "fieldtype": "Small Text"}],
    }])
    calls = []

    def plan(system, messages, tools):
        calls.append(messages[0].text)
        assert "user-chosen name" in system
        return LLMResponse(tool_calls=[ToolCall("propose_mutation", {
            "doctype": "Task Type", "operation": "create", "name": "Test",
            "payload": {"description": "Test"},
        })])

    monkeypatch.setattr(mutation_planner, "get_llm", lambda: SimpleNamespace(generate=plan))
    text = 'Create a Task Type named "QA \\<RUN> team handoff" with "Test" as description.'
    invalid = main.chat(_request(), main.ChatRequest(message=text), USER, CREDS)
    assert "Replace <RUN>" in invalid.answer and invalid.confirmation is None
    follow_up = main.ChatRequest(message="didnt understand", conversation_id=invalid.conversation_id)
    explained = main.chat(_request(), follow_up, USER, CREDS)
    assert "placeholder" in explained.answer and explained.confirmation is None
    assert calls == [] and site.writes == []

    name = "QA 001 team handoff"
    valid = main.ChatRequest(
        message=f'Create a Task Type named "{name}" with "Test" as description.',
        conversation_id=invalid.conversation_id,
    )
    prepared = main.chat(_request(), valid, USER, CREDS)
    card = prepared.confirmation
    assert card is not None and card.document_name == name
    assert {change.field: change.after for change in card.changes} == {"name": name, "description": "Test"}
    assert site.writes == []
    assert main.confirm_change(_decision(card, conversation_id=invalid.conversation_id), USER, CREDS).state == "executed"
    assert site.writes == [("POST", "Task Type", None, {"name": name, "description": "Test"}, None)]


@pytest.mark.parametrize("site", [["Task", "Task Type"]], indirect=True)
@pytest.mark.parametrize(("read_question", "update_question", "should_propose"), [
    ("List all Task Type records I can read. Show the name and description.",
     'Update the description of QA 001 team handoff to "Update"', True),
    ("List Task and Task Type records.",
     'Update the description of QA 001 team handoff to "Update"', False),
    ("List Task Type records.", 'Update its description to "Update"', False),
])
def test_update_follow_up_uses_an_unambiguous_read_doctype_and_current_id(
    site, monkeypatch, read_question, update_question, should_propose,
):
    from app.core.agent import AgentResult
    from app.core.llm.base import Message

    name = "QA 001 team handoff"
    site.doc["name"] = name
    original_run = main.run_agent

    def run(question, *args, **kwargs):
        if question == read_question:
            return AgentResult("Showing records.", [Message("user", question)])
        return original_run(question, *args, **kwargs)

    def plan(system, messages, tools):
        assert "update proposal for Task Type" in system
        assert [message.text for message in messages] == [update_question]
        return LLMResponse(tool_calls=[ToolCall("propose_mutation", {
            "doctype": "Task Type", "operation": "update", "name": name,
            "payload": {"description": "Update"},
        })])

    monkeypatch.setattr(main, "run_agent", run)
    monkeypatch.setattr(mutation_planner, "get_llm", lambda: SimpleNamespace(generate=plan))
    read = main.chat(_request(), main.ChatRequest(message=read_question), USER, CREDS)
    follow_up = main.ChatRequest(message=update_question, conversation_id=read.conversation_id)
    update = main.chat(_request(), follow_up, USER, CREDS)
    assert site.writes == []
    if should_propose:
        assert update.confirmation is not None
        assert (update.confirmation.doctype, update.confirmation.document_name) == ("Task Type", name)
        decision = _decision(update.confirmation, conversation_id=read.conversation_id)
        assert main.confirm_change(decision, USER, CREDS).state == "executed"
        assert site.writes == [("PUT", "Task Type", name, {"description": "Update"}, STAMP)]
    else:
        assert update.confirmation is None


@pytest.mark.parametrize(("site", "doctype"), [
    ([], "user"),
    (["ToDo"], "Custom Employee Request"),
], indirect=["site"])
def test_write_restrictions_are_enforced_before_loading_schema(site, monkeypatch, doctype):
    def unexpected(*args):
        pytest.fail("A blocked DocType must not reach Frappe")

    monkeypatch.setattr(site, "has_document_permission", unexpected)
    request = main.ChatRequest(message=f'Create a record in DocType "{doctype}"')
    response = main.chat(_request(), request, USER, CREDS)
    assert response.confirmation is None
    assert "Chat writes are unavailable for this DocType" in response.answer
    assert site.writes == []


def test_wrong_conversation_cannot_consume_proposal_and_discard_has_no_write(site, monkeypatch):
    card = _propose(monkeypatch, "delete", "ToDo", "TASK-1")
    with pytest.raises(HTTPException) as err:
        main.confirm_change(_decision(card, conversation_id="other"), USER, CREDS)
    assert err.value.status_code == 409
    response = main.confirm_change(_decision(card, "discard"), USER, CREDS)
    assert response.state == "discarded" and site.writes == []
    with pytest.raises(HTTPException) as err:
        main.confirm_change(_decision(card), USER, CREDS)
    assert err.value.status_code == 409


def test_modified_record_or_revoked_permission_blocks_the_write(site, monkeypatch):
    card = _propose(monkeypatch, "update", "ToDo", "TASK-1", description="After")
    site.doc["modified"] = "2026-11-22 10:01:00.000000"
    with pytest.raises(HTTPException) as stale:
        main.confirm_change(_decision(card), USER, CREDS)
    assert stale.value.status_code == 409 and site.writes == []

    card = _propose(monkeypatch, "delete", "ToDo", "TASK-1")
    site.allow = False
    with pytest.raises(HTTPException) as revoked:
        main.confirm_change(_decision(card), USER, CREDS)
    assert revoked.value.status_code == 403 and site.writes == []


@pytest.mark.parametrize(("payload", "message"), [
    ({}, "required fields"),
    ({"description": "New", "priority": "Urgent"}, "available option"),
    ({"description": "New", "posting_date": "wrong"}, "valid Date"),
    ({"description": "New", "company": "Unknown Co"}, "existing link"),
    ({"description": "New", "api_secret": "hidden"}, "unavailable"),
    ({"description": "New", "docstatus": 1}, "unavailable"),
])
def test_invalid_values_never_create_a_draft(site, payload, message):
    request = MutationRequest(operation="create", doctype="ToDo", payload=payload)
    with pytest.raises(MutationFailure, match=message):
        prepare_mutation(site, USER, request)
    assert site.writes == []


def test_new_proposal_expires_superseded_card_and_confirmation_is_atomic(site, monkeypatch):
    binding = Binding("site", "user", "conversation", "session")
    change = prepare_mutation(site, USER, MutationRequest(
        operation="create", doctype="ToDo", payload={"description": "New", "company": "Allowed Co"},
    ))
    store = ConfirmationStore()
    first = store.issue(binding, change)
    second = store.issue(binding, change)
    assert store.pending_card(binding) == second
    for field in ("site", "user", "conversation_id", "session"):
        assert store.pending_card(replace(binding, **{field: "different"})) is None
    with pytest.raises(MutationFailure):
        store.take(binding, first["token"])
    with pytest.raises(MutationFailure):
        store.take(Binding("site", "user", "conversation", "different session"), second["token"])

    def consume():
        try:
            store.take(binding, second["token"])
            return True
        except MutationFailure:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(lambda _: consume(), range(2))) == [False, True]
    assert store.pending_card(binding) is None
    monkeypatch.setattr(confirmation, "TTL_SECONDS", 0)
    expired = store.issue(binding, change)
    assert store.pending_card(binding) is None
    with pytest.raises(MutationFailure):
        store.take(binding, expired["token"])


def test_frappe_mandatory_error_is_safe_and_a_failed_write_is_not_replayed(site, monkeypatch):
    card = _propose(monkeypatch, "create", "ToDo", description="New")
    site.failure = FrappeError(417, "upstream value must not appear", error_type="MandatoryError")
    with pytest.raises(HTTPException) as err:
        main.confirm_change(_decision(card), USER, CREDS)
    assert err.value.status_code == 422
    assert "additional fields" in err.value.detail and "upstream" not in err.value.detail
    with pytest.raises(HTTPException) as repeated:
        main.confirm_change(_decision(card), USER, CREDS)
    assert repeated.value.status_code == 409 and len(site.writes) == 1


def test_frappe_transport_is_user_only_and_forwards_csrf_and_version(monkeypatch):
    sid = extract_credentials(None, "sid=example-session; theme=dark", "csrf-for-session")
    client = FrappeClient(credentials=sid)
    assert client.session.headers["X-Frappe-CSRF-Token"] == "csrf-for-session"
    assert client.session.headers["Cookie"] == "sid=example-session"
    observed = {}

    def send(method, url, **kwargs):
        observed.update(method=method, url=url, **kwargs)
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"name": "TASK-1"}})

    monkeypatch.setattr(client.session, "request", send)
    assert client.update_document("Test Transaction", "TASK-1", {"docstatus": 1}, modified=STAMP)
    assert observed["method"] == "PUT" and observed["url"].endswith("/Test%20Transaction/TASK-1")
    assert observed["json"] == {"docstatus": 1, "modified": STAMP}
    assert observed["allow_redirects"] is False
    with pytest.raises(FrappeError, match="no user login"):
        FrappeClient().delete_document("ToDo", "TASK-1")


def test_free_text_confirmation_never_writes_and_service_mode_cannot_confirm(site, monkeypatch):
    card = _propose(monkeypatch, "delete", "ToDo", "TASK-1")

    def no_model(*args, **kwargs):
        pytest.fail("A pending confirmation reply should skip the model")

    monkeypatch.setattr(main, "run_agent", no_model)
    for message in ("reviewed", "Yes, confirm!", "Discard"):
        response = main.chat(_request(), main.ChatRequest(message=message, conversation_id="mutation_1"), USER, CREDS)
        assert response.confirmation == card and site.writes == []
        assert "Confirm delete" in response.answer
    monkeypatch.setattr(main.settings, "frappe_auth_mode", "service_account")
    with pytest.raises(HTTPException) as err:
        main.confirm_change(_decision(card), USER, CREDS)
    assert err.value.status_code == 403 and site.writes == []


def test_http_confirmation_rejects_model_payload_and_requires_confirmation_token(site, monkeypatch):
    from fastapi.testclient import TestClient

    card = _propose(monkeypatch, "update", "ToDo", "TASK-1", description="After")
    monkeypatch.setitem(main.app.dependency_overrides, main.current_user, lambda: USER)
    headers = {"Authorization": CREDS.authorization, "Origin": "http://testserver"}
    browser = TestClient(main.app)
    data = _decision(card).model_dump()
    response = browser.post("/chat", headers=headers, json={
        "message": "reviewed", "conversation_id": data["conversation_id"],
    })
    assert response.status_code == 200
    assert response.json()["confirmation"] == card.model_dump()
    assert site.writes == []
    assert browser.post("/chat/confirm", headers=headers, json={
        **data, "payload": {"description": "tampered"},
    }).status_code == 422
    assert site.writes == []
    response = browser.post("/chat/confirm", headers=headers, json=data)
    assert response.status_code == 200 and response.json()["state"] == "executed"
    assert browser.post("/chat/confirm", headers=headers, json=data).status_code == 409
    assert browser.get("/mutation_confirmation.js").status_code == 200
    assert site.writes == [("PUT", "ToDo", "TASK-1", {"description": "After"}, STAMP)]
