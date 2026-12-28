import frappe
import requests
from frappe import _
from frappe.utils import cint


def is_billable_user(user, customer_email):
    if not user or not cint(user.get("enabled")):
        return False
    if user.get("name") in frappe.STANDARD_USERS or user.get("user_type") == "Website User":
        return False

    email = (user.get("email") or user.get("name") or "").lower()
    return customer_email.endswith("@onehash.ai") or not email.endswith("@onehash.ai")


def count_active_users(customer_email, exclude_users=(), *, for_update=False):
    filters = {"enabled": 1, "user_type": ["!=", "Website User"]}
    if exclude_users:
        filters["name"] = ["not in", tuple(exclude_users)]
    users = frappe.db.get_values(
        "User", filters, ["name", "email", "user_type", "enabled"], as_dict=True, for_update=for_update
    )
    return sum(is_billable_user(user, customer_email) for user in users)


def validate_user_limit(doc, method=None):
    config = frappe.conf
    if config.get("min_license") is None and config.get("subscription_quantity") is None:
        return

    customer_email = (config.get("customer_email") or "").lower()
    if not is_billable_user(doc, customer_email) or is_billable_user(doc.get_doc_before_save(), customer_email):
        return

    allowance = max(cint(config.get("min_license")), cint(config.get("subscription_quantity")))

    # Serialize seat allocation per site and read committed seat changes under the lock.
    frappe.db.get_value("User", "Administrator", "name", for_update=True)
    if count_active_users(customer_email, for_update=True) < allowance:
        return

    admin_url = config.get("admin_url")
    if admin_url:
        try:
            response = requests.get(
                f"https://{admin_url}/api/method/bettersaas.bettersaas.doctype.saas_sites.saas_sites.user_contacted",
                params={"site_name": frappe.local.site},
                timeout=5,
            )
            response.raise_for_status()
            approval = response.json()
            if isinstance(approval, dict) and cint(approval.get("message")):
                return
        except (requests.RequestException, ValueError):
            frappe.throw(_("The user limit approval service is unavailable. Please try again."))

    frappe.throw(
        _(
            "The user limit for your current plan has been reached. Kindly get in touch with "
            "<b>support@onehash.ai</b> to upgrade."
        )
    )
