"""Unit tests for za_local.payroll_audit: when it records, what it records, and what happens when it cannot (no site data needed)."""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from za_local import payroll_audit as audit

T0 = datetime(2026, 1, 1, 8, 0, 0)
STEP = {"tmp_id": "abcd1234", "verification": {"method": "OTP App"}}
SECRETS = ("synthetic-password", "123456", "abcd1234", "SEEDSEEDSEEDSEED")


def fake_frappe(response=None, cached=b"a@example.invalid"):
	f = MagicMock()
	f.local.response = response
	f.cache.get.return_value = cached
	f.safe_decode.side_effect = lambda v: v.decode()
	f.utils.escape_html.side_effect = lambda v: v
	return f


def written(f):
	return [c.args[0] for c in f.get_doc.call_args_list if c.args[0]["doctype"] != "Error Log"]


def errors(f):
	"""(title, text) of the Error Log rows."""
	rows = [c.args[0] for c in f.get_doc.call_args_list if c.args[0]["doctype"] == "Error Log"]
	return [(r["method"], r["error"]) for r in rows]


class TestPasswordStep(unittest.TestCase):
	def test_event_condition(self):
		self.assertTrue(audit.is_password_step(STEP))
		for other in (
			None,
			{},
			{"message": "Logged In", "home_page": "/desk"},
			{"tmp_id": "x"},
			{**STEP, "home_page": "/desk"},
		):
			self.assertFalse(audit.is_password_step(other))

	def test_one_row_with_account_only(self):
		f = fake_frappe(STEP)
		with patch.object(audit, "frappe", f):
			audit.after_request()
		self.assertEqual(
			written(f),
			[{"doctype": "Activity Log", "user": "a@example.invalid", "subject": audit.PASSWORD_STEP}],
		)
		f.db.commit.assert_called_once()
		self.assertFalse(errors(f))
		self.assertFalse([s for s in SECRETS if s in str(written(f))])

	def test_other_answers_write_nothing(self):
		f = fake_frappe({"message": "Logged In", "home_page": "/desk"})
		with patch.object(audit, "frappe", f):
			audit.after_request()
		f.get_doc.assert_not_called()
		self.assertFalse(errors(f))

	def test_failure_is_visible_and_holds_no_value(self):
		f = fake_frappe(STEP)
		f.get_doc.return_value.insert.side_effect = ValueError("synthetic-password")
		with patch.object(audit, "frappe", f):
			audit.after_request()
		f.db.rollback.assert_called_once()
		title, text = errors(f)[-1]
		self.assertEqual(title, audit.NOT_RECORDED)
		self.assertIn("a@example.invalid", text)
		self.assertIn("ValueError", text)
		self.assertFalse([s for s in SECRETS if s in text])

	def test_missing_account_is_visible(self):
		f = fake_frappe(STEP, cached=None)
		with patch.object(audit, "frappe", f):
			audit.after_request()
		self.assertFalse(written(f))
		self.assertIn("Account: unknown", errors(f)[-1][1])


class TestAlert(unittest.TestCase):
	def run_job(self, sign_ins, mail_error=None, managers=("m@example.invalid",)):
		f = fake_frappe()
		f.get_all.side_effect = [
			[SimpleNamespace(name="row", user="a@example.invalid", creation=T0)],
			sign_ins,
		]
		f.sendmail.side_effect = mail_error
		users = SimpleNamespace(get_system_managers=lambda only_name: list(managers))
		now = T0 + timedelta(seconds=audit.WAIT_SECONDS + 1)
		with (
			patch.object(audit, "frappe", f),
			patch.object(audit, "now_datetime", return_value=now),
			patch.dict("sys.modules", {"frappe.utils.user": users}),
		):
			audit.alert_unfinished_sign_ins()
		return f

	def test_only_expired_and_open_rows_are_read(self):
		flt = self.run_job([]).get_all.call_args_list[0].kwargs["filters"]
		self.assertEqual(flt["subject"], audit.PASSWORD_STEP)
		self.assertEqual(flt["status"], ["is", "not set"])
		self.assertEqual(flt["creation"], ["<", T0 + timedelta(seconds=1)])

	def test_alert_with_account_and_time(self):
		f = self.run_job([])
		f.sendmail.assert_called_once()
		mail = f.sendmail.call_args.kwargs
		self.assertEqual(mail["recipients"], ["m@example.invalid"])
		self.assertIn("a@example.invalid", mail["message"])
		self.assertIn("2026-01-01 08:00:00", mail["message"])
		f.db.set_value.assert_called_once_with(
			"Activity Log", "row", "status", "Closed", update_modified=False
		)

	def test_no_alert_after_a_completed_sign_in(self):
		f = self.run_job([T0 + timedelta(seconds=40)])
		f.sendmail.assert_not_called()
		self.assertEqual(f.db.set_value.call_args.args[3], "Closed")

	def test_a_later_sign_in_does_not_hide_the_event(self):
		self.run_job([T0 + timedelta(seconds=audit.WAIT_SECONDS + 1)]).sendmail.assert_called_once()

	def test_runs_after_scheduled_jobs_only_and_never_stops_them(self):
		f = fake_frappe()
		with (
			patch.object(audit, "frappe", f),
			patch.object(
				audit, "alert_unfinished_sign_ins", side_effect=RuntimeError("synthetic-password")
			) as job,
		):
			audit.after_job(method="frappe.email.queue.flush")
			job.assert_not_called()
			audit.after_job(method=audit.SCHEDULED_JOB)
			job.assert_called_once()
		self.assertNotIn("synthetic-password", errors(f)[-1][1])

	def test_failed_alert_is_visible(self):
		for f in (
			self.run_job([], mail_error=RuntimeError("synthetic-password")),
			self.run_job([], managers=()),
		):
			self.assertEqual(f.db.set_value.call_args.args[3], "Failed")
			self.assertEqual(errors(f)[-1][0], audit.NOT_RECORDED)
			self.assertNotIn("synthetic-password", errors(f)[-1][1])


class FrameworkUser:
	"""Stands for the framework's User class: it puts the protected fields back without a message."""

	doctype, name, new, levels = "User", "a@example.invalid", False, (0,)

	def __init__(self, stored, sent):
		self.stored, self.values = stored, {**stored, **sent}
		self.meta = SimpleNamespace(
			fields=[
				SimpleNamespace(fieldname="bio", fieldtype="Small Text", permlevel=0),
				SimpleNamespace(fieldname="login_after", fieldtype="Int", permlevel=1),
				SimpleNamespace(fieldname="roles", fieldtype="Table", permlevel=1, options="Has Role"),
			]
		)

	def get(self, field):
		return self.values.get(field)

	def is_new(self):
		return self.new

	def get_permlevel_access(self, permission_type):
		return self.levels

	def validate_higher_perm_levels(self):
		for field in ("login_after", "roles"):
			self.values[field] = self.stored[field]


class AuditedUser(audit.ProtectedFieldAudit, FrameworkUser):
	pass


def role(name):
	return SimpleNamespace(name="row-" + name, get=lambda f: name if f == "role" else None)


class TestNothingIsRaised(unittest.TestCase):
	def test_without_a_database(self):
		"""After a finished sign-in or job an error of the recorder must not reach the framework, whatever fails."""
		for broken in ("rollback", "commit"):
			f = fake_frappe(STEP)
			f.get_doc.return_value.insert.side_effect = ValueError("synthetic-password")
			getattr(f.db, broken).side_effect = RuntimeError("synthetic-password")
			with patch.object(audit, "frappe", f):
				audit.after_request()
				with patch.object(audit, "alert_unfinished_sign_ins", side_effect=ValueError):
					audit.after_job(audit.SCHEDULED_JOB)
			self.assertTrue(f.logger.return_value.error.called)
			self.assertNotIn("synthetic-password", str(f.logger.return_value.error.call_args_list))


class TestProtectedFields(unittest.TestCase):
	def setUp(self):
		self.stored = {"bio": "old", "login_after": 0, "roles": [role("Payroll Manager")]}

	def save(self, sent, error=None, new=False, levels=(0,)):
		f = fake_frappe()
		f.session.user = "a@example.invalid"
		f.model.table_fields = ("Table", "Table MultiSelect")
		f.get_meta.return_value.fields = [SimpleNamespace(fieldname="role", permlevel=0)]
		f.get_doc.return_value.insert.side_effect = error
		doc = AuditedUser(self.stored, sent)
		doc.new, doc.levels = new, levels
		with patch.object(audit, "frappe", f):
			doc.validate_higher_perm_levels()
		return f, doc

	def test_names_only(self):
		f, doc = self.save(
			{"login_after": 7, "roles": [role("System Manager"), role("Payroll Manager")], "bio": "new"}
		)
		self.assertEqual(
			written(f),
			[
				{
					"doctype": "Activity Log",
					"user": "a@example.invalid",
					"subject": f"{audit.PROTECTED_FIELDS}: login_after, roles",
					"reference_doctype": "User",
					"reference_name": "a@example.invalid",
				}
			],
		)
		self.assertNotIn("System Manager", str(written(f)))
		self.assertEqual(doc.values, {**self.stored, "bio": "new"})

	def test_ordinary_change_and_new_record_write_nothing(self):
		for sent, new in (({"bio": "new"}, False), ({"login_after": 7}, True)):
			f, _ = self.save(sent, new=new)
			f.get_doc.assert_not_called()

	def test_an_error_in_the_comparison_does_not_stop_the_save(self):
		with patch.object(audit, "undone_changes", side_effect=ValueError("synthetic-password")):
			f, doc = self.save({"login_after": 7})
		self.assertEqual(doc.values["login_after"], 0)
		self.assertIn("ValueError", errors(f)[-1][1])
		self.assertNotIn("synthetic-password", errors(f)[-1][1])

	def test_a_hidden_field_that_arrives_empty_is_no_attempt(self):
		f, _ = self.save({"bio": "new", "roles": []})
		f.get_doc.assert_not_called()
		f, _ = self.save({"roles": []}, levels=(0, 1))
		self.assertEqual(written(f)[0]["subject"], f"{audit.PROTECTED_FIELDS}: roles")

	def test_failure_does_not_stop_the_save_and_is_visible(self):
		f, doc = self.save({"login_after": 7}, error=ValueError("7"))
		f.db.rollback.assert_called_once_with(save_point="payroll_audit")
		self.assertEqual(errors(f)[-1][0], audit.NOT_RECORDED)
		self.assertIn("ValueError", errors(f)[-1][1])
		self.assertEqual(doc.values["login_after"], 0)
