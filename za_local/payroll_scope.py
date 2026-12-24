"""Company control for payroll users, payroll reports and switched-off payroll DocTypes.

TEST IMPLEMENTATION for mb-f.localhost only (Governance ruling of 24 Dec 2026, CS-5). Not merged, not released.

At the pinned Frappe version a user with no User Permission at all is not restricted to any Company, and reports that read tables directly
pass by the record permissions. Four parts close that. Every part can only refuse.

1. Giving access. Saving an enabled User is refused if it would hold a payroll role without a Company permission. Removing or narrowing the
   last Company permission is refused while such a role is held. A disabled account may be saved, enabling it again is checked.
2. Records. For the DocTypes in RECORD_DOCTYPES (payroll_release.py) a payroll user with no Company permission is refused records and gets empty lists.
3. Reports. A payroll report runs only if it is switched on (payroll_release.py) and only for one Company that the user may use:
   - no Company permission: refused;
   - a Company outside the user's Company permissions, or a Company filter that is not one plain name: refused;
   - no Company asked for: the user's only Company is filled in, and with more than one the user must choose;
   - a result row of another Company, or with no Company where the report has that column: the whole answer is refused.
   The checks sit in the Report class, so every caller passes them: the report page, the API, export, dashboards and e-mailed reports.
   Payroll reports are never stored as prepared reports, because a stored result would outlive a change of the user's Company.
4. Switched-off DocTypes. Records are refused and lists are empty for everyone except Administrator.

A Company permission counts only if it applies to all DocTypes. The only exempt account is Administrator, and a switched-off report is
refused to Administrator too.
Limits: code that is run on the server with permissions ignored passes by, and so does a direct database change.
"""

import json

import frappe
from frappe import _

from za_local.payroll_release import (
	DISABLED_DOCTYPES,
	ENABLED_DOCTYPES,
	ENABLED_REPORTS,
	OTHER_PAYROLL_REPORTS,
	PAYROLL_MODULES,
)

PAYROLL_ROLES = frozenset({"Payroll Manager", "Accounts Manager", "Accounts User", "HR Manager", "HR User"})
BREAK_GLASS = frozenset({"Administrator"})


# ---------------------------------------------------------------------------
# Pure helpers (no database access)
# ---------------------------------------------------------------------------


def is_payroll_report(name, module, ref_doctype):
	return (
		module in PAYROLL_MODULES
		or ref_doctype in ENABLED_DOCTYPES
		or ref_doctype in DISABLED_DOCTYPES
		or name in OTHER_PAYROLL_REPORTS
	)


def choose_company(asked, allowed):
	"""(Company to use, None) or (None, reason for the refusal). Only an exact name is accepted."""
	if not allowed:
		return None, "no permission"
	if asked in (None, "", [], {}):
		return (allowed[0], None) if len(allowed) == 1 else (None, "choose")
	if not isinstance(asked, str) or asked not in allowed:
		return None, "not allowed"
	return asked, None


def foreign_rows(columns, rows, allowed):
	"""Number of result rows whose Company is not allowed. Only for reports with a Company column."""
	names = [c.get("fieldname") if isinstance(c, dict) else None for c in columns or []]
	if "company" not in names:
		return 0
	at = names.index("company")
	n = 0
	for row in rows or []:
		if isinstance(row, dict):
			n += bool(row) and row.get("company") not in allowed
		elif isinstance(row, list | tuple) and len(row) > at:
			n += row[at] not in allowed
	return n


# ---------------------------------------------------------------------------
# Who may use which Company
# ---------------------------------------------------------------------------


def has_company(user, but_not=None):
	"""True if the user holds a Company permission that applies to all DocTypes, leaving out the record named but_not."""
	f = {"user": user, "allow": "Company", "for_value": ["is", "set"], "apply_to_all_doctypes": 1}
	if but_not:
		f["name"] = ["!=", but_not]
	return bool(frappe.db.exists("User Permission", f))


def allowed_companies(user):
	return sorted(
		set(
			frappe.get_all(
				"User Permission",
				filters={"user": user, "allow": "Company", "for_value": ["is", "set"], "apply_to_all_doctypes": 1},
				pluck="for_value",
			)
		)
	)


def held_and_active(user):
	if user in BREAK_GLASS or not frappe.db.get_value("User", user, "enabled"):
		return False
	held = frappe.get_all("Has Role", filters={"parenttype": "User", "parent": user}, pluck="role")
	return bool(PAYROLL_ROLES & set(held))


# ---------------------------------------------------------------------------
# 1. Giving access (doc_events)
# ---------------------------------------------------------------------------


def check_user(doc, method=None):
	if doc.name in BREAK_GLASS or not doc.enabled:
		return
	held = sorted(PAYROLL_ROLES & {r.role for r in doc.get("roles") or []})
	if held and not has_company(doc.name):
		frappe.throw(
			_("{0} needs a Company permission before it can hold a payroll role ({1}). Add the Company permission first.").format(
				doc.name, ", ".join(held)
			),
			frappe.PermissionError,
			title=_("Company permission missing"),
		)


def _refuse_removal(user):
	frappe.throw(
		_("This is the last Company permission of {0}, who holds a payroll role. Remove the payroll role first.").format(user),
		frappe.PermissionError,
		title=_("Company permission needed"),
	)


def check_user_permission_change(doc, method=None):
	if doc.is_new():
		return
	old = frappe.db.get_value("User Permission", doc.name, ["user", "allow", "apply_to_all_doctypes"], as_dict=True)
	if not old or old.allow != "Company" or not old.apply_to_all_doctypes or not held_and_active(old.user):
		return
	still = doc.user == old.user and doc.allow == "Company" and doc.for_value and doc.apply_to_all_doctypes
	if not still and not has_company(old.user, but_not=doc.name):
		_refuse_removal(old.user)


def check_user_permission_removal(doc, method=None):
	if doc.allow == "Company" and held_and_active(doc.user) and not has_company(doc.user, but_not=doc.name):
		_refuse_removal(doc.user)


# ---------------------------------------------------------------------------
# 2. Records, and 4. switched-off DocTypes (has_permission and permission_query_conditions)
# ---------------------------------------------------------------------------


def blocked(user):
	return user not in BREAK_GLASS and bool(PAYROLL_ROLES & set(frappe.get_roles(user))) and not has_company(user)


def has_permission(doc, ptype=None, user=None):
	return not blocked(user or frappe.session.user)


def query_conditions(user=None, doctype=None):
	return "1 = 0" if blocked(user or frappe.session.user) else ""


def disabled_has_permission(doc, ptype=None, user=None):
	return (user or frappe.session.user) in BREAK_GLASS


def disabled_query_conditions(user=None, doctype=None):
	return "" if (user or frappe.session.user) in BREAK_GLASS else "1 = 0"


# ---------------------------------------------------------------------------
# 3. Reports
# ---------------------------------------------------------------------------


def _deny(message):
	frappe.throw(message, frappe.PermissionError, title=_("Payroll report"))


def check_enabled(report):
	if report.name not in ENABLED_REPORTS:
		_deny(_("The payroll report {0} is switched off.").format(report.name))


def scoped_filters(filters, user):
	"""The filters with one permitted Company, or a refusal."""
	if isinstance(filters, str):
		filters = json.loads(filters or "{}")
	if filters and not isinstance(filters, dict):
		_deny(_("The filters of a payroll report must be named."))
	filters = dict(filters or {})
	if user in BREAK_GLASS:
		return filters
	company, why = choose_company(filters.get("company"), allowed_companies(user))
	if why == "no permission":
		_deny(_("You need a Company permission before you can run a payroll report."))
	if why == "choose":
		_deny(_("Choose one Company for this payroll report."))
	if why:
		_deny(_("You may not run this payroll report for that Company."))
	filters["company"] = company
	return filters


class PayrollReportScope:
	"""Extension of the Report class (hook extend_doctype_class). Reports outside payroll are passed on unchanged."""

	@property
	def _payroll(self):
		return is_payroll_report(self.name, self.module, self.ref_doctype)

	def is_permitted(self):
		if self._payroll:
			check_enabled(self)
			if frappe.session.user not in BREAK_GLASS and not allowed_companies(frappe.session.user):
				_deny(_("You need a Company permission before you can run a payroll report."))
			self.prepared_report = 0
			self.disable_prepared_report_automation = 1
		return super().is_permitted()

	def execute_script_report(self, filters):
		return self._scoped(super().execute_script_report, filters)

	def execute_query_report(self, filters):
		return self._scoped(super().execute_query_report, filters)

	def _scoped(self, run, filters):
		if not self._payroll:
			return run(filters)
		check_enabled(self)
		self.disable_prepared_report_automation = 1
		user = frappe.session.user
		res = run(scoped_filters(filters, user))
		if user not in BREAK_GLASS and res and len(res) > 1 and foreign_rows(res[0], res[1], allowed_companies(user)):
			_deny(_("The result held records of another Company and was not shown."))
		return res

	def run_query_report(self, filters=None, user=None, *args, **kwargs):
		"""E-mailed reports run in the background for another user than the session user."""
		if self._payroll:
			check_enabled(self)
			filters = scoped_filters(filters, user or frappe.session.user)
		return super().run_query_report(filters, user, *args, **kwargs)

	def run_standard_report(self, filters, limit, user):
		if self._payroll:
			check_enabled(self)
			filters = scoped_filters(filters, user or frappe.session.user)
		return super().run_standard_report(filters, limit, user)


def _is_payroll_report_name(name):
	row = frappe.db.get_value("Report", name, ["name", "module", "ref_doctype", "reference_report"], as_dict=True)
	if not row:
		return False
	return is_payroll_report(row.name, row.module, row.ref_doctype) or bool(
		row.reference_report and row.reference_report != name and _is_payroll_report_name(row.reference_report)
	)


def check_prepared_report(doc, method=None):
	if _is_payroll_report_name(doc.report_name):
		_deny(_("Payroll reports are not stored. Run the report directly."))


def prepared_report_has_permission(doc, ptype=None, user=None):
	return (user or frappe.session.user) in BREAK_GLASS or not _is_payroll_report_name(doc.report_name)
