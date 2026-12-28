from contextlib import ExitStack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.model import document

from clientside import hooks
from clientside.clientside import user_limits


class SeatLimitError(Exception):
    pass


class UserRecord(dict):
    def __init__(self, *, name="person@example.com", enabled=1, user_type="System User", previous=None):
        super().__init__(name=name, email=name, enabled=enabled, user_type=user_type)
        self.previous = previous

    def get_doc_before_save(self):
        return self.previous


class UserSaveStub(UserRecord):
    doctype = "User"
    _action = "save"
    save = document.Document.save
    _save = document.Document._save
    run_before_save_methods = document.Document.run_before_save_methods
    run_method = document.Document.run_method


class TestUserLimits(TestCase):
    def setUp(self):
        self.db = Mock()
        self.db.get_values.return_value = [UserRecord(name="existing@example.com")]
        self.config = {"min_license": 1, "customer_email": "owner@example.com"}
        frappe = SimpleNamespace(
            conf=self.config,
            db=self.db,
            local=SimpleNamespace(site="tenant.example.com"),
            STANDARD_USERS=("Administrator", "Guest"),
            throw=Mock(side_effect=SeatLimitError),
        )
        patcher = patch.object(user_limits, "frappe", frappe)
        patcher.start()
        self.addCleanup(patcher.stop)
        translation = patch.object(user_limits, "_", lambda message: message)
        translation.start()
        self.addCleanup(translation.stop)

    def test_user_validation_hook_enforces_cap(self):
        self.assertEqual(
            hooks.doc_events["User"]["validate"],
            "clientside.clientside.user_limits.validate_user_limit",
        )
        with self.assertRaises(SeatLimitError):
            user_limits.validate_user_limit(UserRecord())
        self.db.get_value.assert_called_once_with("User", "Administrator", "name", for_update=True)
        self.assertTrue(self.db.get_values.call_args.kwargs["for_update"])

    def test_direct_save_dispatches_validation_before_database_write(self):
        user = UserSaveStub(previous=UserRecord(enabled=0))
        user.flags = frappe._dict()
        for method in (
            "check_if_locked", "_set_defaults", "check_permission", "set_user_and_timestamp",
            "set_docstatus", "check_if_latest", "set_parent_in_children", "set_name_in_children",
            "validate_higher_perm_levels", "_validate_links", "reset_seen", "run_notifications", "db_update",
        ):
            setattr(user, method, Mock())

        handler = hooks.doc_events["User"]["validate"]
        with ExitStack() as stack:
            stack.enter_context(patch.object(frappe, "flags", frappe._dict()))
            stack.enter_context(patch.object(frappe, "get_doc_hooks", return_value={"User": {"validate": [handler]}}))
            lookup = stack.enter_context(patch.object(frappe, "get_attr", return_value=user_limits.validate_user_limit))
            stack.enter_context(patch.object(document, "run_webhooks"))
            stack.enter_context(patch.object(document, "run_server_script_for_doc_event"))
            with self.assertRaises(SeatLimitError):
                user.save(ignore_permissions=True)
            lookup.assert_called_once_with(handler)
            user.db_update.assert_not_called()

    def test_reenable_and_portal_promotion_consume_a_seat(self):
        for previous in (UserRecord(enabled=0), UserRecord(user_type="Website User")):
            with self.subTest(previous=previous), self.assertRaises(SeatLimitError):
                user_limits.validate_user_limit(UserRecord(previous=previous))

    def test_existing_seats_and_exempt_users_can_be_saved_at_capacity(self):
        for doc in (
            UserRecord(previous=UserRecord()),
            UserRecord(enabled=0),
            UserRecord(user_type="Website User"),
            UserRecord(name="Administrator"),
            UserRecord(name="staff@onehash.ai"),
        ):
            with self.subTest(doc=doc):
                user_limits.validate_user_limit(doc)
        self.db.get_values.assert_not_called()

    def test_internal_customer_seats_are_counted(self):
        self.config["customer_email"] = "owner@onehash.ai"
        with self.assertRaises(SeatLimitError):
            user_limits.validate_user_limit(UserRecord(name="staff@onehash.ai"))

    def test_purchased_seats_and_remote_approval(self):
        self.config["subscription_quantity"] = 2
        user_limits.validate_user_limit(UserRecord())

        self.config["subscription_quantity"] = 1
        self.config["admin_url"] = "management.example.com"
        with patch.object(user_limits.requests, "get") as get:
            get.return_value.json.return_value = {"message": 1}
            user_limits.validate_user_limit(UserRecord())
            self.assertEqual(get.call_args.kwargs["params"], {"site_name": "tenant.example.com"})

            get.return_value.json.return_value = {"message": "0"}
            with self.assertRaises(SeatLimitError):
                user_limits.validate_user_limit(UserRecord())

    def test_sites_without_license_settings_skip_enforcement(self):
        self.config.clear()
        user_limits.validate_user_limit(UserRecord())
        self.db.get_values.assert_not_called()
