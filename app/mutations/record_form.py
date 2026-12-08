"""Metadata, current values, and permission-scoped choices for guided changes."""

from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from app.agent.retriever import self_filters
from app.auth.security import UserContext
from app.frappe_client.client import FrappeClient, FrappeError
from app.mutations.service import (
    MutationFailure, MutationRequest, Name, describe_mutation_fields, load_mutation_record,
    load_mutation_schema, requires_create_name,
)

FormOperation = Literal["create", "update"]


class RecordForm(BaseModel):
    doctype: Name
    operation: FormOperation = "create"
    name: Name | None = None
    payload: dict[str, JsonValue] = Field(default_factory=dict)


def is_form_follow_up(message: str) -> bool:
    return message.strip(" \t\r\n\\.!?").casefold() in {"use it", "open it", "show it", "open the form"}


def form_schema(client: FrappeClient, user: UserContext, doctype: str,
                operation: FormOperation = "create", name: str | None = None) -> dict:
    types = load_mutation_schema(client, doctype, operation)
    schema = describe_record_form(user, doctype, types, operation)
    if operation == "update" and name:
        doc = load_mutation_record(client, user, MutationRequest(operation=operation, doctype=doctype, name=name))
        schema["modified"] = doc["modified"]
        schema["values"] = {field["fieldname"]: doc.get(field["fieldname"]) for field in schema["fields"]}
    return schema


def describe_record_form(user: UserContext, doctype: str, types: dict[str, dict], operation: FormOperation) -> dict:
    ownership = self_filters(doctype, user)
    if ownership and (not user.employee_id or (operation == "create" and
                      any(field == "name" for field, _, _ in ownership))):
        raise MutationFailure(403, "Chat cannot prepare this change for your account.")
    assigned = {field for field, _, _ in ownership}
    fields = describe_mutation_fields(doctype, operation, types, for_form=True)
    return {"fields": [field for field in fields if field["fieldname"] not in assigned],
            "requires_name": operation == "create" and requires_create_name(types[doctype])}


def link_choices(client: FrappeClient, user: UserContext, doctype: str, path: str, query: str,
                 company: str | None, start: int = 0, operation: FormOperation = "create") -> list[dict]:
    fields = form_schema(client, user, doctype, operation)["fields"]
    segments = path.split(".")
    reference_doctype = doctype
    if len(segments) == 2:
        table = next((field for field in fields if field["fieldname"] == segments[0]), {})
        fields = table.get("child_fields", [])
        reference_doctype = table.get("options", doctype)
    spec = next((field for field in fields if field["fieldname"] == segments[-1]), None)
    if spec is None or spec["type"] != "Link" or not spec["options"]:
        raise MutationFailure(422, "Choose a linked field on this form.")

    target = spec["options"]
    filters = {"is_group": 0} if target == "Warehouse" else {}
    if target == "Warehouse" and company:
        filters["company"] = company
    try:
        return _choices(client, target, query, filters, start)
    except FrappeError as exc:
        if exc.status_code != 403 and exc.error_type != "PermissionError":
            raise
        try:
            return client.search_link(target, query, reference_doctype=reference_doctype,
                                      fieldname=spec["fieldname"], filters=filters, start=start)
        except FrappeError as link_error:
            if link_error.status_code == 403 or link_error.error_type == "PermissionError":
                label = spec.get("label") or spec["fieldname"]
                raise MutationFailure(403, f"Your Frappe account cannot select a value for {label}.") from None
            raise


def draft_choices(client: FrappeClient, user: UserContext, doctype: str, query: str, start: int) -> list[dict]:
    form_schema(client, user, doctype, "update")
    filters = {"docstatus": 0, **{field: value for field, _, value in self_filters(doctype, user)}}
    return _choices(client, doctype, query, filters, start)


def _choices(client: FrappeClient, target: str, query: str, filters: dict, start: int) -> list[dict]:
    title = _title_field(client, target)
    projection = ["name"]
    if title:
        projection.append(title)
    if target == "Item":
        projection.append("stock_uom")
    matches = [["name", "like", f"%{query}%"]] if query else []
    if matches and title:
        matches.append([title, "like", f"%{query}%"])
    try:
        rows = client.get_list(target, projection, filters=filters, or_filters=matches,
                               limit=20, start=start, order_by="name asc")
    except FrappeError as exc:
        if len(projection) == 1 or exc.status_code not in (400, 403, 417, 422):
            raise
        # A user may be allowed to select an ID while extra display fields are restricted.
        rows = client.get_list(target, ["name"], filters=filters, or_filters=matches[:1],
                               limit=20, start=start, order_by="name asc")

    choices = []
    for row in rows:
        name = row.get("name")
        if not isinstance(name, str) or not name:
            continue
        choice = {"value": name, "label": row.get(title) or name}
        if target == "Item" and isinstance(row.get("stock_uom"), str):
            choice["stock_uom"] = row["stock_uom"]
        choices.append(choice)
    return choices


def _title_field(client: FrappeClient, doctype: str) -> str | None:
    try:
        meta = next((doc for doc in client.get_meta(doctype) if doc.get("name") == doctype), {})
    except FrappeError:
        return None  # Link choices can still be read by record ID.
    title = meta.get("title_field")
    return title if isinstance(title, str) and title and title != "name" else None
