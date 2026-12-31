"""Behaviour newer frappe / erpnext releases removed that our sites still rely on.

frappe and erpnext stay unmodified: the functions are wrapped when a request or job starts.
Each wrapper acts only for sites that have this app, and does nothing on releases that do not
have the change. After updating frappe or erpnext, check that everything still applies:

        bench --site SITE execute clientside.compat.status
"""

import sys
from functools import wraps

import frappe
from werkzeug.datastructures import Headers

HIDDEN_HEADERS = ("cookie", "authorization")
ACCOUNT_METHOD = "erpnext.accounts.party.get_party_account"
ITEM_METHOD = "erpnext.stock.get_item_details.get_item_details"


def apply(**kwargs):
    """before_request / before_job hook. Safe to call any number of times."""
    _restore_script_request()
    _restore_reset_password()
    if "erpnext" in frappe.get_installed_apps():
        _relax_account_check()
        _relax_item_check()


def status():
    """Which adjustments are in place. False means the release no longer matches."""
    apply()
    from erpnext.accounts import party
    from erpnext.stock.doctype.item.item import Item
    from frappe.core.doctype.user.user import User
    from frappe.utils import safe_exec

    return {
        "reset_password": _is_applied(getattr(User, "reset_password", None)),
        "server_script_request": _is_applied(safe_exec.get_safe_globals),
        "account_check": _is_applied(getattr(party, "check_account_permission", None)),
        "item_check": _is_applied(Item.check_permission),
    }


def _is_applied(function):
    return bool(getattr(function, "_clientside_compat", False))


def _mark(function):
    function._clientside_compat = True
    return function


def _enabled():
    return "clientside" in frappe.get_installed_apps()


def _called_directly(method):
    """True when a client asked for this method itself, not when the system used it."""
    request = getattr(frappe.local, "request", None)
    if (getattr(frappe.local, "form_dict", None) or {}).get("cmd") == method:
        return True
    return bool(request) and request.path.rstrip("/").endswith("/" + method)


# Server scripts: frappe.request was cut down to .path


def _script_request():
    """The request without cookies or credentials."""
    request = getattr(frappe.local, "request", None)
    if not request:
        return frappe._dict(path="")

    return frappe._dict(
        path=request.path,
        method=request.method,
        args=request.args.copy(),
        headers=Headers(
            [(k, v) for k, v in request.headers if k.lower() not in HIDDEN_HEADERS]
        ),
        remote_addr=request.remote_addr,
    )


def _restore_script_request():
    from frappe.utils import safe_exec

    original = safe_exec.get_safe_globals
    if _is_applied(original):
        return

    @wraps(original)
    def get_safe_globals():
        out = original()
        request = out.frappe.get("request")
        if _enabled() and isinstance(request, dict) and set(request) <= {"path"}:
            out.frappe.request = _script_request()
        return out

    safe_exec.get_safe_globals = _mark(get_safe_globals)


# Web form list pages: get_form_data puts a list of choices into a Link field's "options",
# and newer releases refuse to serialise that, so the list's filter boxes fail.


@frappe.whitelist(methods=["POST", "PUT"], allow_guest=True)
def get_form_data(
    doctype: str,
    docname: str | None = None,
    web_form_name: str | None = None,
    web_form_request_key: str | None = None,
):
    from frappe.website.doctype.web_form import web_form

    extra = {"web_form_request_key": web_form_request_key} if web_form_request_key else {}
    out = web_form.get_form_data(doctype=doctype, docname=docname, web_form_name=web_form_name, **extra)

    choices = {}
    for row in out.web_form.web_form_fields:
        if isinstance(row.options, list):
            choices[row.name], row.options = row.options, None
    if choices:
        data = out.web_form.as_dict(no_nulls=True)
        for row in data["web_form_fields"]:
            if row.get("name") in choices:
                row["options"] = choices[row["name"]]
        out.web_form = data
    return out


# Email templates and scripts call user.reset_password(), which became private. It comes back
# for portal users only, so a template can never produce a reset link for a staff account.


def _restore_reset_password():
    from frappe.core.doctype.user.user import User

    if hasattr(User, "reset_password"):
        return

    def reset_password(self, send_email=False, password_expired=False):
        if not _enabled():
            frappe.throw("User.reset_password is not available on this site.")
        if self.user_type != "Website User":
            # a staff member who is also a parent signs in as usual
            return frappe.utils.get_url("/login?staff=1")
        # templates render read-only; saving the reset key is the one write allowed here
        rendering = frappe.local.flags.get("in_render_safe_exec")
        frappe.local.flags.in_render_safe_exec = 0
        try:
            return self._reset_password(
                send_email=send_email, password_expired=password_expired
            )
        finally:
            frappe.local.flags.in_render_safe_exec = rendering

    User.reset_password = _mark(reset_password)


# Invoices are built on behalf of users (portal applicants, staff without accounting roles)
# who have no Account or Item permission. Direct calls to the endpoints are still checked.


def _relax_account_check():
    from erpnext.accounts import party

    original = getattr(party, "check_account_permission", None)
    if not original or _is_applied(original):
        return

    @wraps(original)
    def check_account_permission(account):
        if not _enabled() or _called_directly(ACCOUNT_METHOD):
            original(account)

    party.check_account_permission = _mark(check_account_permission)


def _relax_item_check():
    from erpnext.stock import get_item_details
    from erpnext.stock.doctype.item.item import Item

    building = get_item_details._get_item_details.__code__
    original = Item.check_permission
    if _is_applied(original) or "check_permission" not in building.co_names:
        return

    @wraps(original)
    def check_permission(self, permtype="read", permlevel=None):
        # only the check made while filling a document's item row; every other one stays
        if (
            permtype == "read"
            and sys._getframe(1).f_code is building
            and _enabled()
            and not _called_directly(ITEM_METHOD)
        ):
            return
        return original(self, permtype, permlevel)

    Item.check_permission = _mark(check_permission)
