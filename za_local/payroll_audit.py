"""Records two kinds of attempt that the framework leaves without a named record. It only records.

It refuses nothing, allows nothing, and changes no permission and no value of the record that is saved.

1. A correct password without the second factor (finding F9-04).
   At the password step one Activity Log row is written: account and time, no status. After each scheduled job of the framework, so at
   least every five minutes, rows older than WAIT_SECONDS are looked at. No code can be accepted any more then:
   - a completed sign-in of the account followed: the row gets the status "Closed" and no alert is sent;
   - no sign-in followed: the System Managers get one alert with account and time, and the row gets the status "Closed";
   - the alert could not be queued: the row gets the status "Failed" and the Error Log names the event.
2. A change of a protected field of a User record that the framework undoes without a message (finding ID-13).
   One Activity Log row is written: acting account, affected record and the names of the fields.

Never recorded: passwords, codes, tokens and field values.
If a record cannot be written, the sign-in or the save goes on as before, and the Error Log names the event and the kind of error only.
Limits:
- if the save itself fails afterwards, it is rolled back together with this record and with an Error Log row about it. The user then sees
  the error of the framework;
- a protected field that the account may not even see arrives empty with every ordinary save of the form. An empty value for such a field
  is therefore not recorded.
"""

from contextlib import suppress
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

PASSWORD_STEP = "Password accepted, second factor not completed yet"
PROTECTED_FIELDS = "Change of protected fields not applied"
ALERT = "Sign-in stopped after the password step"
NOT_RECORDED = "Payroll audit: event not recorded"
# the longest time that the framework keeps an unfinished sign-in (frappe.twofactor.cache_2fa_data)
WAIT_SECONDS = 300
SCHEDULED_JOB = "frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job"


# ---------------------------------------------------------------------------
# Pure helpers (no database access)
# ---------------------------------------------------------------------------


def is_password_step(response):
	"""True for the answer that asks for the second factor. A completed sign-in names a home page."""
	response = response or {}
	return bool(response.get("tmp_id") and response.get("verification") and not response.get("home_page"))


def undone_changes(sent, kept, readable):
	"""Names of the fields where the framework kept another value than the one that was sent. See the limit on empty values above."""
	return sorted(
		name for name in kept if kept[name] != sent.get(name) and (sent.get(name) or name in readable)
	)


def followed_by_sign_in(started, sign_ins):
	"""True if one of the sign-in times lies after the password step and before the code expired."""
	return any(started <= at <= started + timedelta(seconds=WAIT_SECONDS) for at in sign_ins)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _write(user, subject, **reference):
	frappe.get_doc({"doctype": "Activity Log", "user": user, "subject": subject, **reference}).insert(
		ignore_permissions=True, ignore_links=True
	)


def _to_log_file(text):
	"""The last resort. If the log file cannot be written either, there is no place left, and the sign-in, the save or the job goes on."""
	with suppress(Exception):
		frappe.logger("payroll_audit").error(text)


def _not_recorded(event, account, error):
	"""The kind of error only. The text of an error can hold values, and so can the request that frappe.log_error would add to the row.

	This must not stop the sign-in, the save or the job either. If even this row cannot be written, the log file of the site says so.
	"""
	text = f"Event: {event}. Account: {account}. Error: {type(error).__name__}"
	try:
		frappe.get_doc({"doctype": "Error Log", "method": NOT_RECORDED, "error": text}).insert(ignore_permissions=True)
	except Exception as e:
		_to_log_file(f"{NOT_RECORDED}. {text}. Error Log: {type(e).__name__}")


def _after_failure(event, account, error):
	"""For the places where the framework has committed already. Nothing may be raised from here, also not without a database."""
	try:
		frappe.db.rollback()
		_not_recorded(event, account, error)
		frappe.db.commit()
	except Exception as e:
		_to_log_file(f"{NOT_RECORDED}. Event: {event}. Account: {account}. Database: {type(e).__name__}")


# ---------------------------------------------------------------------------
# 1. Password step without the second factor
# ---------------------------------------------------------------------------


def after_request(response=None, request=None):
	"""Hook after_request. The request has been answered and committed already."""
	if not is_password_step(frappe.local.response):
		return
	account = "unknown"
	try:
		cached = frappe.cache.get(frappe.local.response["tmp_id"] + "_usr")
		if not cached:
			raise LookupError
		account = frappe.safe_decode(cached)
		_write(account, PASSWORD_STEP)
		frappe.db.commit()
	except Exception as e:
		_after_failure(PASSWORD_STEP, account, e)


def after_job(method=None, kwargs=None, result=None):
	"""Hook after_job. The job has been finished and committed already, and an error here must not reach it."""
	if method != SCHEDULED_JOB:
		return
	try:
		alert_unfinished_sign_ins()
	except Exception as e:
		_after_failure(ALERT, "unknown", e)


def alert_unfinished_sign_ins():
	rows = frappe.get_all(
		"Activity Log",
		filters={
			"subject": PASSWORD_STEP,
			"status": ["is", "not set"],
			"creation": ["<", now_datetime() - timedelta(seconds=WAIT_SECONDS)],
		},
		fields=["name", "user", "creation"],
		order_by="creation asc",
	)
	for row in rows:
		status = "Closed"
		try:
			# Two jobs can end at the same time. The second one waits here and then finds the row taken.
			if not frappe.db.get_value(
				"Activity Log", {"name": row.name, "status": ["is", "not set"]}, "name", for_update=True
			):
				frappe.db.commit()
				continue
			sign_ins = frappe.get_all(
				"Activity Log",
				filters={
					"user": row.user,
					"operation": "Login",
					"status": "Success",
					"creation": [">=", row.creation],
				},
				pluck="creation",
			)
			if not followed_by_sign_in(row.creation, sign_ins):
				_alert(row.user, row.creation)
		except Exception as e:
			frappe.db.rollback()
			status = "Failed"
			_not_recorded(ALERT, row.user, e)
		frappe.db.set_value("Activity Log", row.name, "status", status, update_modified=False)
		frappe.db.commit()


def _alert(account, at):
	from frappe.utils.user import get_system_managers

	recipients = get_system_managers(only_name=True)
	if not recipients:
		raise LookupError
	frappe.sendmail(
		recipients=recipients,
		subject=ALERT,
		message=(
			f"Account: {frappe.utils.escape_html(account)}<br>Time: {at:%Y-%m-%d %H:%M:%S}<br>"
			"The password was correct and the second factor was not completed."
		),
	)


# ---------------------------------------------------------------------------
# 2. Protected fields of a User record
# ---------------------------------------------------------------------------


class ProtectedFieldAudit:
	"""Extension of the User class (hook extend_doctype_class). The framework's own method does its work unchanged."""

	def validate_higher_perm_levels(self):
		sent, error = self._try(self._protected_values)
		super().validate_higher_perm_levels()
		if self.is_new():
			return
		account = frappe.session.user
		names = []
		if not error:
			names, error = self._try(self._undone, sent)
		if names:
			_done, error = self._try(self._record, account, names)
		if error:
			_not_recorded(PROTECTED_FIELDS, account, error)

	def _try(self, run, *args, **kwargs):
		"""(result, None) or (None, error)."""
		try:
			return run(*args, **kwargs), None
		except Exception as e:
			return None, e

	def _record(self, account, names):
		frappe.db.savepoint("payroll_audit")
		try:
			_write(
				account,
				f"{PROTECTED_FIELDS}: {', '.join(names)}",
				reference_doctype=self.doctype,
				reference_name=self.name,
			)
		except Exception:
			frappe.db.rollback(save_point="payroll_audit")
			raise

	def _undone(self, sent):
		levels = self.get_permlevel_access("read")
		readable = {df.fieldname for df in self.meta.fields if df.permlevel in levels}
		return undone_changes(sent, self._protected_values(), readable)

	def _protected_values(self):
		"""Values of the protected fields, held in memory for the comparison only."""
		out = {}
		for df in self.meta.fields:
			if df.fieldtype in frappe.model.table_fields:
				columns = [c for c in frappe.get_meta(df.options).fields if df.permlevel or c.permlevel]
				if columns:
					out[df.fieldname] = [
						(
							row.name if not df.permlevel else None,
							*(str(row.get(c.fieldname) or "") for c in columns),
						)
						for row in self.get(df.fieldname) or []
					]
			elif df.permlevel:
				out[df.fieldname] = str(self.get(df.fieldname) or "")
		return out
