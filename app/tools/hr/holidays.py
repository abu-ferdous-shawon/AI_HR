import datetime
import logging

from app.frappe_client.client import FrappeError, get_frappe_client
from app.auth.security import UserContext
from app.tools.common import resolve_range, to_int
from app.tools.registry import tool

MAX_HOLIDAYS = 60
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
log = logging.getLogger(__name__)


def _assigned_list(frappe, employee_id, department, company, today):
    """Holiday list from Holiday List Assignment: the person, then department, then company."""
    for kind, target in (("Employee", employee_id), ("Department", department),
                         ("Company", company)):
        if not target:
            continue
        try:
            rows = frappe.get_list(
                "Holiday List Assignment", ["holiday_list", "from_date"],
                filters=[["applicable_for", "=", kind], ["assigned_to", "=", target],
                         ["docstatus", "!=", 2]],
                order_by="from_date desc", limit=20)
        except FrappeError as exc:
            if exc.status_code == 404 or exc.error_type == "DoesNotExistError":
                return None  # Older installations use the Company default.
            log.warning("Could not verify Holiday List Assignment (HTTP %s)", exc.status_code)
            raise
        rows = [r for r in rows if r.get("holiday_list")]
        if rows:
            current = [r for r in rows if str(r.get("from_date") or "") <= today.isoformat()]
            return (current or rows)[0]["holiday_list"]
    return None


def fetch_holidays(ctx: UserContext, start: datetime.date, end: datetime.date,
                   include_weekly_off: bool = False, limit: int = MAX_HOLIDAYS) -> dict:
    """Holidays of the list assigned to this employee (or the company default)."""
    frappe = get_frappe_client()
    rows = frappe.get_list("Employee", ["holiday_list", "department", "company"],
                           filters={"name": ctx.employee_id}, limit=1)
    row = rows[0] if rows else {}

    list_name = row.get("holiday_list")
    if not list_name:
        list_name = _assigned_list(frappe, ctx.employee_id, row.get("department"),
                                   row.get("company"), datetime.date.today())
    if not list_name and row.get("company"):
        list_name = frappe.get_doc("Company", row["company"]).get("default_holiday_list")
    if not list_name:
        return {"holiday_list": None, "holidays": [],
                "note": "No holiday list is assigned to you or to your company."}

    entries = []
    for h in frappe.get_doc("Holiday List", list_name).get("holidays") or []:
        try:
            day = datetime.date.fromisoformat(str(h.get("holiday_date")))
        except ValueError:
            continue
        entries.append((day, {"date": day.isoformat(), "weekday": WEEKDAYS[day.weekday()],
                              "holiday": (h.get("description") or "").strip(),
                              "weekly_off": bool(h.get("weekly_off"))}))
    entries.sort(key=lambda pair: pair[0])

    today = datetime.date.today()
    public: list[dict] = []        # public holidays inside the asked range
    weekly: list[dict] = []        # weekly offs inside the asked range
    weekly_days: set[int] = set()  # which weekdays are the weekly off
    next_public = next_weekly = None
    for day, item in entries:
        if item["weekly_off"]:
            weekly_days.add(day.weekday())
            if day >= today and next_weekly is None:
                next_weekly = item
        elif day >= today and next_public is None:
            next_public = item
        if start <= day <= end:
            (weekly if item["weekly_off"] else public).append(item)

    shown = sorted(public + (weekly if include_weekly_off else []), key=lambda i: i["date"])
    return {
        "holiday_list": list_name,
        "holidays": shown[:limit],              # public holidays (plus weekly offs only if asked)
        "truncated": len(shown) > limit,
        "public_holiday_count": len(public),
        "weekly_off_count": len(weekly),
        "weekly_off_days": [WEEKDAYS[i] for i in sorted(weekly_days)],
        "next_public_holiday": next_public,     # from today onward, whatever the range
        "next_weekly_off": next_weekly,
    }


@tool(
    name="get_holidays",
    requires_employee=True,
    description=(
        "Get the days off that apply to the logged-in person, for a year or a "
        "date range (default: this year). For the next N holidays set upcoming_count. "
        "Public holidays are in 'holidays'. "
        "Weekly offs (such as Friday and Saturday) are summarised in "
        "'weekly_off_days', 'weekly_off_count' and 'next_weekly_off', and are "
        "listed in 'holidays' only when include_weekly_off is true. Also gives "
        "'next_public_holiday'. Use it for 'when is the next holiday?', "
        "'holidays in March' or 'which days am I off?'."
    ),
    parameters={"type": "object", "properties": {
        "year": {"type": "integer", "description": "Calendar year, e.g. 2026."},
        "from_date": {"type": "string", "description": "Start date, YYYY-MM-DD."},
        "to_date": {"type": "string", "description": "End date, YYYY-MM-DD."},
        "include_weekly_off": {"type": "boolean",
                               "description": "Also list every weekly off day. Default false."},
        "upcoming_count": {"type": "integer", "description": "Return this many dates from today onward."},
    }},
)
def get_holidays(ctx: UserContext, year=None, from_date=None, to_date=None,
                 include_weekly_off=None, upcoming_count=None) -> dict:
    start, end = resolve_range(year, from_date, to_date)
    limit = to_int(upcoming_count, "upcoming_count", 1, MAX_HOLIDAYS)
    if limit is not None:
        start = datetime.date.today()
        end = start + datetime.timedelta(days=365)
    result = fetch_holidays(ctx, start, end, bool(include_weekly_off), limit or MAX_HOLIDAYS)
    return {"from_date": start.isoformat(), "to_date": end.isoformat(), **result}
