import frappe
from frappe.client import save as clientside_save
from frappe.desk.form.save import savedocs as clientside_savedocs

from clientside.clientside.access_control import reject_restricted_doctype_payload


@frappe.whitelist(methods=["POST", "PUT"])
def save(doc):
    reject_restricted_doctype_payload(doc)
    return clientside_save(doc)


@frappe.whitelist(methods=["POST", "PUT"])
def savedocs(doc, action):
    reject_restricted_doctype_payload(doc)
    return clientside_savedocs(doc, action)


@frappe.whitelist()
def schedule_files_backup():
    frappe.msgprint(
        "This page is not available in this version of OneHash CRM. Please visit OneHash Backups page"
    )
