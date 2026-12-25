"""Tests of za_local.payroll_scope and za_local.payroll_audit through the real framework and database, without mocks of either.

Synthetic data only. The rows are written directly, because these tests are about who may see a row, not about how payroll makes one.
Everything is rolled back.
"""

import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.desk.query_report import run
from frappe.utils import add_to_date, now_datetime
from werkzeug.test import EnvironBuilder

from za_local import payroll_audit, payroll_scope
from za_local.payroll_release import (
	COMPANY_FIELD,
	DISABLED_DOCTYPES,
	ENABLED_DOCTYPES,
	OPEN_FUNCTIONS,
	RECORD_DOCTYPES,
	SHARED_DOCTYPES,
)
from za_local.utils.hrms_detection import is_hrms_installed

A, B = "ZZ Scope A", "ZZ Scope B"
USER = "zz-scope-a@example.invalid"
QUERY_REPORT = "ZZ Scope Query"
# Looked at by hand: it names Payroll Entry only as a kind of ledger voucher.
NO_SALARY_DATA = {"Accounts Receivable"}


def row(doctype, name, **values):
	doc = frappe.get_doc({"doctype": doctype, "name": name, **values})
	doc.flags.name_set = True
	doc.db_insert()
	return doc


@unittest.skipUnless(is_hrms_installed(), "payroll needs HRMS")
class SiteCase(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("zz_scope")
		self.addCleanup(self.undo)
		for company in (A, B):
			row("Company", company, company_name=company, abbr=company[-1] + "ZZ", default_currency="ZAR", country="South Africa")
			row("Employee", f"ZZ-EMP-{company[-1]}", first_name="Synthetic", company=company, status="Active")
		row("User", USER, email=USER, first_name="Synthetic", enabled=1, user_type="System User")
		self.role("HR Manager")
		self.permission = row(
			"User Permission", "zz-scope-perm", user=USER, allow="Company", for_value=A, apply_to_all_doctypes=1
		)
		self.forget()

	def undo(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="zz_scope")
		self.forget()

	def forget(self):
		frappe.clear_cache(user=USER)
		frappe.cache.hdel("user_permissions", USER)
		frappe.local.role_permissions = {}

	def role(self, name):
		row("Has Role", f"zz-role-{name}", parent=USER, parenttype="User", parentfield="roles", role=name)
		self.forget()

	def read_right(self, doctype):
		"""The role may read the DocType, so a refusal below comes from the control and not from a missing role right."""
		row(
			"Custom DocPerm", f"zz-perm-{doctype}", parent=doctype, role="HR Manager", permlevel=0, read=1, report=1, select=1
		)
		frappe.clear_cache(doctype=doctype)
		self.addCleanup(frappe.clear_cache, doctype=doctype)

	def names(self, doctype):
		frappe.set_user(USER)
		try:
			return sorted(n for n in frappe.get_list(doctype, pluck="name", limit=0) if n.startswith("ZZ-"))
		finally:
			frappe.set_user("Administrator")

	def may_read(self, doctype, name):
		return frappe.has_permission(doctype, "read", doc=name, user=USER)


class TestRecords(SiteCase):
	def fill(self, doctype):
		field = COMPANY_FIELD[doctype]
		for key, company in (("A", A), ("B", B), ("N", None)):
			value = company if field == "company" else (company and f"ZZ-EMP-{key}")
			if doctype != "Employee" or key == "N":
				row(doctype, f"ZZ-{key}" if doctype != "Employee" else "ZZ-EMP-N", **{field: value})

	def test_only_records_of_the_own_company(self):
		for doctype in COMPANY_FIELD:
			with self.subTest(doctype):
				self.read_right(doctype)
				self.fill(doctype)
				p = "ZZ-EMP-" if doctype == "Employee" else "ZZ-"
				self.assertEqual(self.names(doctype), [p + "A"])
				self.assertEqual([self.may_read(doctype, p + k) for k in "ABN"], [True, False, False])

	def test_no_record_without_a_company_permission(self):
		frappe.db.delete("User Permission", {"name": self.permission.name})
		self.forget()
		for doctype in COMPANY_FIELD:
			with self.subTest(doctype):
				self.read_right(doctype)
				self.fill(doctype)
				self.assertEqual(self.names(doctype), [])
				self.assertFalse(self.may_read(doctype, "ZZ-EMP-A" if doctype == "Employee" else "ZZ-A"))

	def test_tax_tables_for_every_company(self):
		self.read_right("Income Tax Slab")
		for key, company in (("A", A), ("B", B), ("N", None)):
			row("Income Tax Slab", f"ZZ-{key}", company=company)
		self.assertEqual(self.names("Income Tax Slab"), ["ZZ-A", "ZZ-N"])
		self.assertEqual([self.may_read("Income Tax Slab", f"ZZ-{k}") for k in "ABN"], [True, False, True])

	def test_every_enabled_doctype_with_a_company_is_covered(self):
		own_rule = {"EMP501 Reconciliation"}
		for doctype in ENABLED_DOCTYPES:
			fields = {f.options for f in frappe.get_meta(doctype).get_link_fields()}
			if fields & {"Company", "Employee"}:
				self.assertIn(doctype, {*COMPANY_FIELD, *SHARED_DOCTYPES, *own_rule})

	def test_permission_for_one_doctype_does_not_count(self):
		frappe.db.set_value("User Permission", self.permission.name, "applicable_for", "ToDo")
		self.forget()
		self.assertFalse(payroll_scope.has_company(USER))
		self.assertEqual(payroll_scope.allowed_companies(USER), [])
		self.assertEqual(self.names("Employee"), [])


	def test_foreign_employee_on_a_record_of_the_own_company(self):
		"""The payroll code would read the salary of that Employee."""
		employees = [d for d, field in COMPANY_FIELD.items() if frappe.get_meta(d).has_field("employee") and d != "Employee"]
		self.assertIn("Salary Slip", employees)
		for doctype in employees:
			with self.subTest(doctype):
				self.read_right(doctype)
				own = {"doctype": doctype, "company": A, "employee": "ZZ-EMP-A"}
				self.assertTrue(payroll_scope.has_permission(frappe.get_doc(own), "create", USER))
				self.assertFalse(payroll_scope.has_permission(frappe.get_doc({**own, "employee": "ZZ-EMP-B"}), "create", USER))
				self.assertFalse(payroll_scope.has_permission(frappe.get_doc({**own, "employee": "ZZ-EMP-B", "name": "x"}), "read", USER))
				saved = row(doctype, "ZZ-A", company=A, employee="ZZ-EMP-A")
				saved.employee = "ZZ-EMP-B"
				self.assertFalse(payroll_scope.has_permission(saved, "write", USER))

	def test_a_foreign_record_cannot_be_handed_in_as_an_own_one(self):
		"""The framework asks about the values that the user sends, not about the saved ones."""
		for doctype in COMPANY_FIELD:
			if doctype == "Employee":
				continue
			with self.subTest(doctype):
				self.read_right(doctype)
				for key, company, employee in (("B", B, "ZZ-EMP-B"), ("N", None, None)):
					doc = row(doctype, f"ZZ-{key}", company=company, employee=employee)
					doc.update({"company": A, "employee": "ZZ-EMP-A"})
					self.assertFalse(payroll_scope.has_permission(doc, "write", USER))
				doc = row(doctype, "ZZ-A", company=A, employee="ZZ-EMP-A")
				self.assertTrue(payroll_scope.has_permission(doc, "write", USER))
				if COMPANY_FIELD[doctype] == "company":
					doc.company = None
					self.assertFalse(payroll_scope.has_permission(doc, "write", USER))

	def test_a_saved_record_stays_when_the_employee_moves(self):
		saved = row("Salary Slip", "ZZ-A", company=A, employee="ZZ-EMP-A")
		saved.set("__islocal", None)
		frappe.db.set_value("Employee", "ZZ-EMP-A", "company", B)
		self.assertTrue(payroll_scope.has_permission(frappe.get_doc("Salary Slip", "ZZ-A"), "read", USER))

	def test_switched_off_doctypes(self):
		self.role("System Manager")
		for doctype in DISABLED_DOCTYPES:
			with self.subTest(doctype):
				if frappe.get_meta(doctype).issingle:
					self.assertFalse(payroll_scope.disabled_has_permission(frappe.get_doc({"doctype": doctype}), "read", USER))
					continue
				self.read_right(doctype)
				row(doctype, "ZZ-X", company=A, employee="ZZ-EMP-A")
				self.assertEqual(self.names(doctype), [])
				self.assertFalse(self.may_read(doctype, "ZZ-X"))
				for ptype in ("create", "write", "submit", "cancel", "delete"):
					self.assertFalse(frappe.has_permission(doctype, ptype, doc="ZZ-X", user=USER))
				frappe.set_user(USER)
				self.assertRaises(frappe.PermissionError, frappe.get_doc({"doctype": doctype, "company": A}).insert)
				frappe.set_user("Administrator")

	def people_doctypes(self):
		for doctype in frappe.get_all("DocType", filters={"istable": 0, "issingle": 0, "is_virtual": 0}, pluck="name"):
			company, employee = payroll_scope.people_fields(doctype)
			if (company or employee) and frappe.db.table_exists(doctype):
				yield doctype, company, employee

	def test_other_records_about_people(self):
		found = {doctype for doctype, _company, _employee in self.people_doctypes()}
		self.assertTrue({"Attendance", "Leave Application", "Expense Claim", "Employee Checkin", "Employee Referral"} <= found)
		self.assertFalse(found & {"Journal Entry", "GL Entry", "Sales Invoice", "Account", *RECORD_DOCTYPES, *DISABLED_DOCTYPES})
		for doctype, company, employee in self.people_doctypes():
			with self.subTest(doctype):
				self.read_right(doctype)
				for key, own in (("A", A), ("B", B), ("N", None)):
					links = frappe.get_meta(doctype).get("fields", {"fieldtype": "Link", "options": "Company"}) if company else []
					values = {df.fieldname: own for df in links}
					values.update({field: own and f"ZZ-EMP-{key}" for field in employee})
					row(doctype, f"ZZ-{key}", **values)
				# whether a record without a Company is shown is a setting of the framework (strict user permissions)
				self.assertEqual([n for n in self.names(doctype) if n != "ZZ-N"], ["ZZ-A"])
				self.assertEqual([self.may_read(doctype, "ZZ-" + k) for k in "AB"], [True, False])
				if company and employee:
					row(doctype, "ZZ-M", company=A, **{field: "ZZ-EMP-B" for field in employee})
					self.assertNotIn("ZZ-M", self.names(doctype))
					self.assertFalse(self.may_read(doctype, "ZZ-M"))

	def test_a_foreign_record_about_people_cannot_be_handed_in_as_an_own_one(self):
		self.read_right("Attendance")
		row("Attendance", "ZZ-B", company=B, employee="ZZ-EMP-B")
		doc = frappe.get_doc({"doctype": "Attendance", "name": "ZZ-B", "company": A, "employee": "ZZ-EMP-A"})
		self.assertFalse(payroll_scope.people_has_permission(doc, "write", USER))
		doc.name = "ZZ-NEW"
		self.assertTrue(payroll_scope.people_has_permission(doc, "create", USER))

	def test_other_records_about_people_without_a_company_permission(self):
		frappe.db.delete("User Permission", {"name": self.permission.name})
		self.forget()
		for doctype in ("Attendance", "Leave Application", "Expense Claim", "Employee Checkin"):
			with self.subTest(doctype):
				self.read_right(doctype)
				row(doctype, "ZZ-A", employee="ZZ-EMP-A")
				self.assertEqual(self.names(doctype), [])
				self.assertFalse(self.may_read(doctype, "ZZ-A"))

	def test_permission_for_a_parent_company(self):
		"""The framework adds the child Companies of a permitted Company. For payroll the permission counts for the named Company alone."""
		last = frappe.db.sql("select max(rgt) from `tabCompany`")[0][0] or 0
		frappe.db.set_value("Company", A, {"is_group": 1, "lft": last + 1, "rgt": last + 4}, update_modified=False)
		frappe.db.set_value("Company", B, {"parent_company": A, "lft": last + 2, "rgt": last + 3}, update_modified=False)
		self.forget()
		self.assertIn(B, str(frappe.permissions.get_user_permissions(USER)["Company"]))
		for doctype in ("Employee", "Salary Slip", "EMP201 Submission", "EMP501 Reconciliation", "Attendance"):
			with self.subTest(doctype):
				self.read_right(doctype)
				p = "ZZ-EMP-" if doctype == "Employee" else "ZZ-"
				for key, company in (("A", A), ("B", B)):
					if doctype != "Employee":
						row(doctype, p + key, company=company)
				self.assertEqual(self.names(doctype), [p + "A"])
				self.assertFalse(self.may_read(doctype, p + "B"))

	def payroll_entry(self, *keys, **values):
		"""As the Desk hands in a payroll entry that is not saved, with these employees in its table."""
		return frappe.get_doc({
			"doctype": "Payroll Entry", "company": A, "validate_attendance": 1, "start_date": "2026-01-01", "end_date": "2026-01-31",
			"employees": [{"employee": f"ZZ-EMP-{key}"} for key in keys], **values,
		})

	def test_foreign_employee_in_the_table_of_a_payroll_entry(self):
		from frappe.handler import run_doc_method

		self.read_right("Payroll Entry")
		for key in "AB":
			frappe.db.set_value("Employee", f"ZZ-EMP-{key}", "date_of_joining", "2020-01-01")

		def answer(*keys):
			doc = {**self.payroll_entry(*keys).as_dict(), "name": "new-payroll-entry-1", "__islocal": 1}
			frappe.set_user(USER)
			request = EnvironBuilder(path="/api/method/run_doc_method", method="POST").get_request()
			try:
				with (
					patch.object(frappe.local, "request", request, create=True),
					patch.object(frappe.local, "response", frappe._dict(docs=[])),
				):
					run_doc_method("get_employees_with_unmarked_attendance", docs=frappe.as_json(doc))
					return str(frappe.local.response)
			finally:
				frappe.set_user("Administrator")

		self.assertIn("'employee': 'ZZ-EMP-A'", answer("A"))
		self.assertRaises(frappe.PermissionError, answer, "B")
		self.assertRaises(frappe.PermissionError, answer, "A", "B")

	def test_a_saved_payroll_entry_stays_when_an_employee_moves(self):
		self.read_right("Payroll Entry")
		row("Payroll Entry", "ZZ-A", company=A)
		row("Payroll Employee Detail", "ZZ-A1", parent="ZZ-A", parenttype="Payroll Entry", parentfield="employees", employee="ZZ-EMP-A", idx=1)
		frappe.db.set_value("Employee", "ZZ-EMP-A", "company", B)
		self.assertTrue(self.may_read("Payroll Entry", "ZZ-A"))
		doc = frappe.get_doc("Payroll Entry", "ZZ-A")
		doc.append("employees", {"employee": "ZZ-EMP-B"})
		self.assertFalse(payroll_scope.has_permission(doc, "write", USER))

	def test_links_to_foreign_records(self):
		row("Employee", "ZZ-EMP-A2", first_name="Synthetic", company=A, status="Active")
		for key, company in (("A", A), ("B", B)):
			row("Salary Structure", f"ZZ-{key}", company=company)
			row("Leave Application", f"ZZ-{key}", company=company, employee=f"ZZ-EMP-{key}")
			row("Attendance Request", f"ZZ-R{key}", company=None, employee=f"ZZ-EMP-{key}")
			own = {"company": A, "employee": "ZZ-EMP-A"}
			for values in (
				{"doctype": "Salary Slip", **own, "salary_structure": f"ZZ-{key}"},
				{"doctype": "Additional Salary", **own, "ref_doctype": "Leave Application", "ref_docname": f"ZZ-{key}"},
				{"doctype": "Employee", "company": A, "reports_to": f"ZZ-EMP-{key}"},
				{"doctype": "Attendance", **own, "leave_application": f"ZZ-{key}"},
				{"doctype": "Training Event", "company": A, "employees": [{"employee": f"ZZ-EMP-{key}"}]},
				{"doctype": "Attendance", **own, "attendance_request": f"ZZ-R{key}"},
				{"doctype": "Training Result", "employees": [{"employee": f"ZZ-EMP-{key}"}]},
			):
				with self.subTest(values["doctype"], key=key):
					doc = frappe.get_doc(values)
					hooks = (payroll_scope.has_permission, payroll_scope.people_has_permission)
					allowed = all(hook(doc, "read", USER) for hook in hooks if hook is hooks[1] or doc.doctype in RECORD_DOCTYPES)
					self.assertEqual(allowed, key == "A")

	def test_every_payroll_role_is_limited(self):
		for role in sorted(payroll_scope.PAYROLL_ROLES):
			with self.subTest(role):
				frappe.db.delete("Has Role", {"parent": USER})
				self.role(role)
				doc = frappe.get_doc("Employee", "ZZ-EMP-B")
				self.assertFalse(payroll_scope.has_permission(doc, "read", USER))
				self.assertIn(A, payroll_scope.query_conditions(USER, "Employee"))
				self.assertNotIn(B, payroll_scope.query_conditions(USER, "Employee"))

	def test_active_tax_directive_of_a_foreign_employee(self):
		from za_local.sa_payroll.doctype.tax_directive.tax_directive import get_active_directive

		self.read_right("Tax Directive")
		for key, company in (("A", A), ("B", B)):
			row(
				"Tax Directive", f"ZZ-{key}", company=company, employee=f"ZZ-EMP-{key}", docstatus=1, status="Active",
				effective_from="2026-01-01",
			)
		frappe.set_user(USER)
		self.assertEqual(get_active_directive("ZZ-EMP-A", "2026-06-01").name, "ZZ-A")
		self.assertIsNone(get_active_directive("ZZ-EMP-B", "2026-06-01"))


class TestRequests(SiteCase):
	OPEN_SEARCH = "hrms.payroll.doctype.payroll_entry.payroll_entry.get_payroll_entries_for_jv"

	def ask(self, method, user=USER, **values):
		"""As the framework handles a request: the before_request hooks, then the function that the name leads to."""
		frappe.set_user(user)
		try:
			request = EnvironBuilder(path="/api/method/" + method, method="POST").get_request()
			with (
				patch.object(frappe.local, "request", request, create=True),
				patch.object(frappe.local, "form_dict", frappe._dict(values)),
			):
				for hook in frappe.get_hooks("before_request"):
					frappe.get_attr(hook)()
				form = {k: v for k, v in frappe.local.form_dict.items() if k != "cmd"}
				return frappe.call(frappe.override_whitelisted_method(method), **form)
		finally:
			frappe.set_user("Administrator")

	def search(self, **values):
		found = self.ask("frappe.desk.search.search_link", doctype="Payroll Entry", query=self.OPEN_SEARCH, page_length=50, **values)
		return sorted(r["value"] for r in found if r["value"].startswith("ZZ-"))

	def test_search_for_payroll_entries(self):
		for key, company in (("A", A), ("B", B)):
			row("Payroll Entry", f"ZZ-{key}", company=company, docstatus=1)
		own = {"doctype": "Payroll Entry", "start": 0, "page_len": 50, "filters": {}}
		self.assertEqual(self.search(txt="ZZ-", user="Administrator"), ["ZZ-A", "ZZ-B"])
		plain = "zz-plain@example.invalid"
		row("User", plain, email=plain, first_name="Synthetic", enabled=1, user_type="System User")
		self.assertEqual(self.search(txt="ZZ-", user=plain), [])
		self.read_right("Payroll Entry")
		self.assertEqual(self.search(txt="ZZ-"), ["ZZ-A"])
		self.assertEqual(self.search(txt=B, searchfield="company"), [])
		direct = self.ask(self.OPEN_SEARCH, txt="ZZ-", searchfield="name", **own)
		self.assertEqual([r[0] for r in direct], ["ZZ-A"])


	def test_replacements_take_the_same_values(self):
		"""If a new HRMS version changes one of these functions, this test shows it."""
		for name, replacement in OPEN_FUNCTIONS.items():
			with self.subTest(name):
				old, new = frappe.get_attr(name), frappe.get_attr(replacement)
				self.assertIn(old, frappe.whitelisted)
				self.assertIn(new, frappe.whitelisted)
				self.assertEqual(*(list(inspect.signature(inspect.unwrap(f)).parameters) for f in (old, new)))
				self.assertEqual(frappe.get_hooks("override_whitelisted_methods")[name][-1], replacement)

	def plain_user(self):
		plain = "zz-plain@example.invalid"
		row("User", plain, email=plain, first_name="Synthetic", enabled=1, user_type="System User")
		return plain

	def test_search_for_the_employees_of_a_payroll_entry(self):
		query = "hrms.payroll.doctype.payroll_entry.payroll_entry.employee_query"
		needed = ("Payroll Entry", "Employee", "Salary Structure", "Salary Structure Assignment")
		for doctype in needed:
			self.read_right(doctype)
		for key, company in (("A", A), ("B", B)):
			row(
				"Salary Structure", f"ZZ-{key}", company=company, docstatus=1, is_active="Yes", currency="ZAR",
				payroll_frequency="Monthly", salary_slip_based_on_timesheet=0,
			)
			row(
				"Salary Structure Assignment", f"ZZ-{key}", company=company, docstatus=1, employee=f"ZZ-EMP-{key}",
				salary_structure=f"ZZ-{key}", from_date="2026-01-01", currency="ZAR", payroll_payable_account="ZZ-PAYABLE",
			)
			frappe.db.set_value("Employee", f"ZZ-EMP-{key}", {"employee_name": "ZZ Person", "date_of_joining": "2020-01-01"})

		def found(company, user=USER):
			filters = {
				"company": company, "currency": "ZAR", "payroll_frequency": "Monthly", "salary_slip_based_on_timesheet": 0,
				"start_date": "2027-01-01", "end_date": "2027-01-31", "payroll_payable_account": "ZZ-PAYABLE",
			}
			searched = self.ask(
				"frappe.desk.search.search_link", user=user, doctype="Employee", txt="", query=query, filters=filters, page_length=50
			)
			called = self.ask(
				query, user=user, doctype="Employee", txt="", searchfield="name", start=0, page_len=50, filters=dict(filters)
			)
			self.assertEqual([r["value"] for r in searched], [r[0] for r in called])
			return [r[0] for r in called]

		self.assertEqual([found(c, "Administrator") for c in (A, B)], [["ZZ-EMP-A"], ["ZZ-EMP-B"]])
		plain = self.plain_user()
		self.assertEqual([found(c, plain) for c in (A, B)], [[], []])
		self.assertEqual([found(c) for c in (A, B)], [["ZZ-EMP-A"], []])
		for wrong in (None, "", ["in", [A, B]], ["like", "%"]):
			self.assertEqual(found(wrong), [])
		for doctype in needed:
			with self.subTest(without=doctype):
				right = {"parent": doctype, "role": "HR Manager", "permlevel": 0}
				frappe.db.set_value("Custom DocPerm", right, "read", 0)
				frappe.clear_cache(doctype=doctype)
				self.forget()
				self.assertFalse(frappe.has_permission(doctype, "read", user=USER))
				self.assertEqual([found(c) for c in (A, B)], [[], []])
				frappe.db.set_value("Custom DocPerm", right, "read", 1)
				frappe.clear_cache(doctype=doctype)
				self.forget()
				self.assertEqual(found(A), ["ZZ-EMP-A"])
		row("User Permission", "zz-scope-one", user=USER, allow="Company", for_value=B, applicable_for="Employee")
		self.forget()
		self.assertEqual(found(B), [])
		frappe.db.delete("User Permission", {"user": USER})
		self.forget()
		self.assertEqual([found(c) for c in (A, B)], [[], []])

	def test_approvers_and_referrals_of_a_foreign_employee(self):
		approver = self.plain_user()
		query = "hrms.hr.doctype.department_approver.department_approver.get_approvers"
		referral = "hrms.hr.doctype.employee_referral.employee_referral.create_additional_salary"
		self.read_right("Employee Referral")
		self.read_right("Employee")
		for key in "AB":
			frappe.db.set_value("Employee", f"ZZ-EMP-{key}", "leave_approver", approver)
			row("Employee Referral", f"ZZ-{key}", referrer=f"ZZ-EMP-{key}")

		for key, company in (("A", A), ("B", B)):
			row("Department", f"ZZ-DEP-{key}", department_name=f"ZZ-DEP-{key}", company=company)

		def approvers(key, user=USER, **more):
			filters = {"employee": f"ZZ-EMP-{key}", "doctype": "Leave Application", **more}
			return len(self.ask(query, user=user, doctype="User", txt="", searchfield="name", start=0, page_len=20, filters=filters))

		self.assertEqual([approvers("A"), approvers("B"), approvers("A", approver)], [1, 0, 0])
		self.assertEqual([approvers("A", department=f"ZZ-DEP-{key}") for key in "AB"], [1, 0])
		self.assertEqual(approvers("A", department=["in", ["ZZ-DEP-B"]]), 0)
		self.assertEqual(self.ask(referral, employee_referral="ZZ-A").employee, "ZZ-EMP-A")
		self.assertRaises(frappe.PermissionError, self.ask, referral, employee_referral="ZZ-B")
		self.assertRaises(frappe.PermissionError, self.ask, referral, user=approver, employee_referral="ZZ-A")


class TestGivingAccess(SiteCase):
	def test_bulk_removal_leaves_no_access(self):
		"""The framework deletes the rows without asking a hook."""
		from frappe.core.doctype.user_permission.user_permission import clear_user_permissions

		self.role("System Manager")
		clear_user_permissions(USER, "Company")
		self.forget()
		self.assertEqual(self.names("Employee"), [])
		self.assertFalse(self.may_read("Employee", "ZZ-EMP-A"))

	def test_role_through_a_real_save(self):
		frappe.db.delete("User Permission", {"name": self.permission.name})
		doc = frappe.get_doc("User", USER)
		doc.append("roles", {"role": "HR User"})
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_role_profile_and_switching_an_account_on(self):
		frappe.db.delete("User Permission", {"name": self.permission.name})
		frappe.db.delete("Has Role", {"parent": USER})
		row("Role Profile", "ZZ Profile", role_profile="ZZ Profile")
		row("Has Role", "zz-role-profile", parent="ZZ Profile", parenttype="Role Profile", parentfield="roles", role="HR User")
		self.forget()
		doc = frappe.get_doc("User", USER)
		doc.append("role_profiles", {"role_profile": "ZZ Profile"})
		self.assertRaises(frappe.PermissionError, doc.save)
		row("Has Role", "zz-role-off", parent=USER, parenttype="User", parentfield="roles", role="HR User")
		frappe.db.set_value("User", USER, "enabled", 0)
		self.forget()
		doc = frappe.get_doc("User", USER)
		doc.enabled = 1
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_last_company_permission_stays(self):
		doc = frappe.get_doc("User Permission", self.permission.name)
		doc.applicable_for = "ToDo"
		self.assertRaises(frappe.PermissionError, doc.save)
		self.assertRaises(frappe.PermissionError, frappe.delete_doc, "User Permission", self.permission.name)

	def test_payroll_role_needs_a_company(self):
		frappe.db.delete("User Permission", {"name": self.permission.name})
		self.assertRaises(frappe.PermissionError, payroll_scope.check_user, frappe.get_doc("User", USER))


class TestShares(SiteCase):
	def share(self, doctype, name, **values):
		doc = frappe.get_doc({"doctype": "DocShare", "share_doctype": doctype, "share_name": name, "read": 1, **values})
		doc.flags.ignore_share_permission = True  # as HRMS does it
		return doc.insert(ignore_permissions=True)

	def test_payroll_records_are_not_shared(self):
		row("Prepared Report", "ZZ-PR", report_name="Salary Register")
		names = {"Employee": "ZZ-EMP-B", "Prepared Report": "ZZ-PR"}
		for doctype in ("Salary Slip", "IRP5 Certificate", "Salary Component", DISABLED_DOCTYPES[0]):
			row(doctype, "ZZ-S", company=B)
			names[doctype] = "ZZ-S"
		for doctype, name in names.items():
			for target in ({"user": USER}, {"everyone": 1}):
				with self.subTest(f"{doctype} {target}"):
					self.assertRaises(frappe.PermissionError, self.share, doctype, name, **target)

	def shared_with(self, doctype, name, user):
		self.share(doctype, name, user=user)
		shared = frappe.has_permission(doctype, "read", doc=name, user=user)
		frappe.db.delete("DocShare", {"share_doctype": doctype, "share_name": name})
		return shared

	def test_shares_of_stored_reports_about_employees(self):
		from frappe.core.doctype.prepared_report.prepared_report import download_attachment

		plain = "zz-plain@example.invalid"
		row("User", plain, email=plain, first_name="Synthetic", enabled=1, user_type="System User")
		for report in ("Monthly Attendance Sheet", "Employee Leave Balance"):
			with self.subTest(report):
				row("Prepared Report", f"ZZ-{report}", report_name=report, status="Completed")
				self.assertRaises(frappe.PermissionError, self.share, "Prepared Report", f"ZZ-{report}", user=USER)
				self.assertRaises(frappe.PermissionError, self.share, "Prepared Report", f"ZZ-{report}", everyone=1)
				self.assertTrue(self.shared_with("Prepared Report", f"ZZ-{report}", plain))
				frappe.set_user(USER)
				self.assertRaises((frappe.PermissionError, frappe.ValidationError), download_attachment, f"ZZ-{report}")
				frappe.set_user("Administrator")
		# shared first, and then the user gets a payroll role
		self.share("Prepared Report", "ZZ-Employee Leave Balance", user=plain)
		row("User Permission", "zz-plain-perm", user=plain, allow="Company", for_value=A, apply_to_all_doctypes=1)
		doc = frappe.get_doc("User", plain)
		doc.append("roles", {"role": "HR User"})
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_shares_of_every_other_limited_record(self):
		names = {}
		for doctype in frappe.get_all("DocType", filters={"istable": 0, "issingle": 0, "is_virtual": 0}, pluck="name"):
			company, employee = payroll_scope.people_fields(doctype)
			if (company or employee) and frappe.db.table_exists(doctype):
				row(doctype, "ZZ-B", **({"company": B} if company else {}), **{field: "ZZ-EMP-B" for field in employee})
				names[doctype] = "ZZ-B"
		row("Salary Slip", "ZZ-SLIP-B", company=B, employee="ZZ-EMP-B")
		row("File", "ZZ-FILE", file_name="x", attached_to_doctype="Salary Slip", attached_to_name="ZZ-SLIP-B", is_private=1)
		row("Tag Link", "ZZ-TAG", tag="x", document_type="Salary Slip", document_name="ZZ-SLIP-B")
		row("Auto Repeat", "ZZ-AUTO", reference_doctype="Salary Slip", reference_document="ZZ-SLIP-B")
		row("Contract", "ZZ-CONTRACT", party_type="Employee", party_name="ZZ-EMP-B")
		names.update({"File": "ZZ-FILE", "Tag Link": "ZZ-TAG", "Auto Repeat": "ZZ-AUTO", "Contract": "ZZ-CONTRACT"})
		for doctype, name in names.items():
			for target in ({"user": USER}, {"everyone": 1}):
				with self.subTest(f"{doctype} {target}"):
					self.assertRaises(frappe.PermissionError, self.share, doctype, name, **target)

	def test_names_and_titles_of_foreign_records(self):
		"""Tags, repeat rules and contracts name a record or an employee."""
		self.read_right("Salary Slip")
		for doctype in ("Tag Link", "Auto Repeat", "Contract"):
			self.read_right(doctype)
		for key, company in (("A", A), ("B", B)):
			row("Salary Slip", f"ZZ-{key}", company=company, employee=f"ZZ-EMP-{key}", _user_tags=",zztag")
			frappe.db.set_value("Salary Slip", f"ZZ-{key}", "_user_tags", ",zztag")
			row("Tag Link", f"ZZ-{key}", tag="zztag", document_type="Salary Slip", document_name=f"ZZ-{key}", title="Synthetic")
			row("Auto Repeat", f"ZZ-{key}", reference_doctype="Salary Slip", reference_document=f"ZZ-{key}")
			row("Contract", f"ZZ-{key}", party_type="Employee", party_name=f"ZZ-EMP-{key}")
		row("Contract", "ZZ-C", party_type="Customer", party_name="x")
		for doctype in ("Tag Link", "Auto Repeat", "Contract"):
			with self.subTest(doctype):
				self.assertEqual([self.may_read(doctype, f"ZZ-{key}") for key in "AB"], [True, False])
				self.assertNotIn("ZZ-B", self.names(doctype))
		self.assertEqual(self.names("Contract"), ["ZZ-A", "ZZ-C"])
		tagged = "frappe.desk.doctype.tag.tag.get_tagged_docs"
		replacement = frappe.get_attr(frappe.override_whitelisted_method(tagged))
		self.assertEqual(sorted(r[0] for r in replacement("Salary Slip", "%zztag%")), ["ZZ-A", "ZZ-B"])
		frappe.set_user(USER)
		self.assertEqual([r[0] for r in replacement("Salary Slip", "%zztag%")], ["ZZ-A"])

	def test_a_foreign_record_cannot_be_opened_by_changing_what_it_names(self):
		"""The user hands in a saved record of Company B with another party, target or report. What is saved counts too."""
		row("Salary Slip", "ZZ-SLIP-B", company=B, employee="ZZ-EMP-B")
		saved = {
			"Contract": {"party_type": "Employee", "party_name": "ZZ-EMP-B"},
			"Payment Entry": {"party_type": "Employee", "party": "ZZ-EMP-B", "company": A},
			"File": {"attached_to_doctype": "Salary Slip", "attached_to_name": "ZZ-SLIP-B", "file_name": "x"},
			"Tag Link": {"document_type": "Salary Slip", "document_name": "ZZ-SLIP-B"},
			"Auto Repeat": {"reference_doctype": "Salary Slip", "reference_document": "ZZ-SLIP-B"},
			"Prepared Report": {"report_name": "Monthly Attendance Sheet"},
			"Leave Application": {"employee": "ZZ-EMP-B", "company": B},
			"Journal Entry": {"company": B},
			"Salary Slip": {"employee": "ZZ-EMP-B", "company": B},
		}
		for doctype, values in saved.items():
			row(doctype, "ZZ-B", **values)
			others = {"company": A, "employee": "ZZ-EMP-A", "party_type": "Customer", "party": "x", "party_name": "x", "report_name": "ToDo"}
			others.update({field: "ToDo" for field in ("attached_to_doctype", "document_type", "reference_doctype")})
			others.update({field: "x" for field in ("attached_to_name", "document_name", "reference_document")})
			for changed in ({k: others[k] for k in values if k in others}, dict.fromkeys(values)):
				with self.subTest(doctype, changed=changed):
					doc = frappe.get_doc({"doctype": doctype, "name": "ZZ-B", **changed})
					hooks = [*frappe.get_hooks("has_permission").get(doctype, []), "za_local.payroll_scope.people_has_permission"]
					hooks = [hook for hook in hooks if hook.startswith("za_local.payroll_scope")]
					self.assertFalse(all(frappe.get_attr(hook)(doc, ptype="write", user=USER) for hook in hooks))

	def test_tags_and_files_of_contracts_and_payments(self):
		for doctype in ("Tag Link", "Auto Repeat", "File", "Contract", "Payment Entry"):
			self.read_right(doctype)
		for target, party in (("Contract", "party_name"), ("Payment Entry", "party")):
			for key, party_type, name in (("A", "Employee", "ZZ-EMP-A"), ("B", "Employee", "ZZ-EMP-B"), ("C", "Customer", "ZZ-EMP-B")):
				row(target, f"ZZ-{key}", **{"party_type": party_type, party: name}, **({"company": A} if target == "Payment Entry" else {}))
				of = f"ZZ-{target}-{key}"
				row("Tag Link", of, tag="x", document_type=target, document_name=f"ZZ-{key}")
				row("Auto Repeat", of, reference_doctype=target, reference_document=f"ZZ-{key}")
				row("File", of, file_name="x", attached_to_doctype=target, attached_to_name=f"ZZ-{key}", is_private=0)
			for doctype in ("Tag Link", "Auto Repeat", "File"):
				with self.subTest(doctype, target=target):
					shown = [n for n in self.names(doctype) if n.startswith(f"ZZ-{target}-")]
					self.assertEqual(shown, [f"ZZ-{target}-A", f"ZZ-{target}-C"])
					self.assertEqual([self.may_read(doctype, f"ZZ-{target}-{key}") for key in "ABC"], [True, False, True])
					self.assertRaises(frappe.PermissionError, self.share, doctype, f"ZZ-{target}-B", user=USER)

	def test_list_of_stored_reports(self):
		self.role("System Manager")
		for name, report in (("ZZ-1", "Salary Register"), ("ZZ-2", "Monthly Attendance Sheet"), ("ZZ-3", "Document Share Report")):
			row("Prepared Report", name, report_name=report, filters='{"employee": "ZZ-EMP-B"}')
		self.assertEqual(self.names("Prepared Report"), ["ZZ-3"])

	def test_employee_without_a_company(self):
		self.read_right("Employee Checkin")
		row("Employee", "ZZ-EMP-0", first_name="Synthetic", company="", status="Active")
		row("Employee Checkin", "ZZ-0", employee="ZZ-EMP-0")
		row("Contract", "ZZ-0", party_type="Employee", party_name="ZZ-EMP-0")
		for left in (True, False):
			if not left:
				frappe.db.delete("User Permission", {"name": self.permission.name})
				self.forget()
			self.assertEqual(self.names("Employee Checkin"), [])
			for doctype in ("Employee Checkin", "Contract"):
				self.assertFalse(payroll_scope.people_has_permission(frappe.get_doc(doctype, "ZZ-0"), "read", USER))
		self.assertTrue(payroll_scope.foreign_links(frappe.get_doc({"doctype": "Attendance", "employee": "ZZ-EMP-0"}), [A]))

	def test_change_of_a_role_profile(self):
		"""The framework saves every user of the profile, so the check of the user runs."""
		row("Role Profile", "ZZ Profile", role_profile="ZZ Profile")
		plain = "zz-plain@example.invalid"
		row("User", plain, email=plain, first_name="Synthetic", enabled=1, user_type="System User")
		row("User Role Profile", "zz-urp", parent=plain, parenttype="User", parentfield="role_profiles", role_profile="ZZ Profile")
		row("Has Role", "zz-role-profile", parent="ZZ Profile", parenttype="Role Profile", parentfield="roles", role="HR User")
		self.assertRaises(frappe.PermissionError, frappe.get_doc("Role Profile", "ZZ Profile").update_all_users)
		self.assertFalse(frappe.db.exists("Has Role", {"parent": plain, "role": "HR User"}))

	def test_shares_of_records_about_people(self):
		approver = "zz-approver@example.invalid"
		row("User", approver, email=approver, first_name="Synthetic", enabled=1, user_type="System User")
		for key, company in (("A", A), ("B", B)):
			for doctype in ("Leave Application", "Employee Checkin"):
				row(doctype, f"ZZ-{key}", employee=f"ZZ-EMP-{key}", company=company)
		for doctype in ("Leave Application", "Employee Checkin"):
			with self.subTest(doctype):
				self.share(doctype, "ZZ-A", user=USER)
				self.share(doctype, "ZZ-B", user=approver)
				self.assertRaises(frappe.PermissionError, self.share, doctype, "ZZ-B", user=USER)
				self.assertRaises(frappe.PermissionError, self.share, doctype, "ZZ-A", everyone=1)
				self.assertFalse(self.may_read(doctype, "ZZ-B"))
		# the approver of Company B gets a payroll role for Company A
		row("User Permission", "zz-approver-perm", user=approver, allow="Company", for_value=A, apply_to_all_doctypes=1)
		doc = frappe.get_doc("User", approver)
		doc.append("roles", {"role": "HR User"})
		self.assertRaises(frappe.PermissionError, doc.save)
		# the payroll user changes from Company A to Company B
		row("User Permission", "zz-scope-perm-b", user=USER, allow="Company", for_value=B, apply_to_all_doctypes=1)
		self.forget()
		self.assertRaises(frappe.PermissionError, frappe.delete_doc, "User Permission", self.permission.name)
		doc = frappe.get_doc("User Permission", self.permission.name)
		doc.for_value = B
		self.assertRaises(frappe.PermissionError, payroll_scope.check_user_permission_change, doc)
		frappe.db.delete("DocShare", {"user": USER})
		frappe.delete_doc("User Permission", self.permission.name)
		self.assertEqual(payroll_scope.allowed_companies(USER), [B])

	def test_names_of_files_on_foreign_records(self):
		self.read_right("Employee Checkin")
		self.read_right("Salary Slip")
		row("File", "ZZ-loose", file_name="x", is_private=0)
		row("File", "ZZ-stored", file_name="x", attached_to_doctype="Prepared Report", attached_to_name="ZZ", is_private=0)
		for doctype in ("Employee Checkin", "Salary Slip"):
			row(doctype, "ZZ-B", employee="ZZ-EMP-B", company=B)
			row("File", f"ZZ-{doctype}", file_name=f"ZZ-{doctype}", attached_to_doctype=doctype, attached_to_name="ZZ-B", is_private=1)
			row("File", f"ZZ-open-{doctype}", file_name="x", attached_to_doctype=doctype, attached_to_name="ZZ-B", is_private=0)
			self.assertFalse(self.may_read("File", f"ZZ-{doctype}"))
		self.assertEqual(self.names("File"), ["ZZ-loose"])

	def test_other_records_are_shared_as_before(self):
		row("ToDo", "ZZ-T", description="x")
		self.assertTrue(self.share("ToDo", "ZZ-T", user=USER).name)

	def test_an_older_share_is_found(self):
		row("Salary Slip", "ZZ-S", company=B)
		row("DocShare", "ZZ-OLD", share_doctype="Salary Slip", share_name="ZZ-S", user=USER, read=1)
		self.assertIn("ZZ-OLD", payroll_scope.payroll_shares())


class TestReports(SiteCase):
	def setUp(self):
		super().setUp()
		self.read_right("Salary Slip")
		for key, company in (("A", A), ("B", B)):
			row("Salary Slip", f"ZZ-{key}", company=company, employee=f"ZZ-EMP-{key}")
		switched_on = patch.object(payroll_scope, "ENABLED_REPORTS", (*payroll_scope.ENABLED_REPORTS, QUERY_REPORT))
		switched_on.start()
		self.addCleanup(switched_on.stop)

	def report(self, query):
		"""A real query report. It has no column list, so the framework takes the columns from the database, as text."""
		frappe.db.delete("Report", {"name": QUERY_REPORT})
		row(
			"Report", QUERY_REPORT, report_name=QUERY_REPORT, ref_doctype="Salary Slip", module="Payroll",
			report_type="Query Report", is_standard="No", query=query,
		)
		frappe.clear_document_cache("Report", QUERY_REPORT)

	def run_as_user(self):
		frappe.set_user(USER)
		try:
			return [r for r in run(QUERY_REPORT, filters={})["result"] if isinstance(r, dict)]
		finally:
			frappe.set_user("Administrator")

	def test_query_report_with_text_columns(self):
		for column in ("company", "Company", "`Company:Link/Company:120`", "`Employer:Link/Company:120`"):
			with self.subTest(column):
				every = f"select name as `Name:Data:120`, company as {column} from `tabSalary Slip` where name like 'ZZ-%%'"
				self.report(every)
				self.assertRaises(frappe.PermissionError, self.run_as_user)
				self.report(every + " and company = %(company)s")
				self.assertEqual([r["name"] for r in self.run_as_user()], ["ZZ-A"])

	def test_result_without_a_company_column_is_refused(self):
		self.report("select name as `Name:Data:120` from `tabSalary Slip` where name like 'ZZ-%%'")
		self.assertRaises(frappe.PermissionError, self.run_as_user)

	def test_mailed_report_is_checked_for_its_user(self):
		"""The background job runs as Administrator for the user of the report."""
		self.report("select name, company from `tabSalary Slip` where name like 'ZZ-%%'")
		report = frappe.get_doc("Report", QUERY_REPORT)
		self.assertRaises(frappe.PermissionError, report.get_data, user=USER, filters={})
		self.assertIsNone(frappe.flags.payroll_report_user)
		self.assertEqual(len(report.get_data(user="Administrator", filters={})[1]), 2)

	def test_real_salary_register(self):
		filters = {"from_date": "2026-01-01", "to_date": "2026-12-31", "docstatus": "Submitted"}
		frappe.db.set_value(
			"Salary Slip", {"name": ["like", "ZZ-%"]},
			{"docstatus": 1, "start_date": "2026-12-01", "end_date": "2026-12-31", "currency": "ZAR", "exchange_rate": 1},
		)

		def companies(**asked):
			frappe.set_user(USER)
			try:
				rows = run("Salary Register", filters={**filters, **asked})["result"]
			finally:
				frappe.set_user("Administrator")
			return sorted({r["company"] for r in rows if isinstance(r, dict) and r.get("company")})

		self.assertEqual(companies(), [A])
		self.assertRaises(frappe.PermissionError, companies, company=B)
		row("User Permission", "zz-scope-perm-b", user=USER, allow="Company", for_value=B, apply_to_all_doctypes=1)
		self.forget()
		self.assertRaises(frappe.PermissionError, companies)
		self.assertEqual(companies(company=B), [B])
		self.assertEqual(self.names("Salary Slip"), ["ZZ-A", "ZZ-B"])

	def test_real_emp201_report_and_its_export(self):
		from frappe.desk.query_report import export_query

		self.read_right("EMP201 Submission")
		for key, company in (("A", A), ("B", B)):
			row("EMP201 Submission", f"ZZ-{key}", company=company, docstatus=1, submission_period_start_date="2026-12-01", submission_period_end_date="2026-12-31")
		dates = {"from_date": "2026-12-01", "to_date": "2026-12-31"}
		frappe.set_user(USER)
		self.assertNotIn(B, str(run("EMP201 Report", filters={**dates, "company": A})["result"]))
		refused = (frappe.PermissionError, frappe.ValidationError)  # the framework may refuse the filter first
		self.assertRaises(refused, run, "EMP201 Report", filters={**dates, "company": B})
		for report in ("EMP201 Report", "Salary Register"):
			form = {"report_name": report, "file_format_type": "CSV", "filters": frappe.as_json({**dates, "company": B})}
			with patch.object(frappe.local, "form_dict", frappe._dict(form)):
				self.assertRaises(refused, export_query)

	def test_report_view_in_the_desk(self):
		from frappe.desk import reportview

		form = {"doctype": "Salary Slip", "fields": '["name", "company"]', "start": 0, "page_length": 50}
		frappe.set_user(USER)
		with patch.object(frappe.local, "form_dict", frappe._dict(form)):
			self.assertNotIn(B, str(reportview.get()))
		with patch.object(frappe.local, "form_dict", frappe._dict(form)):
			self.assertIn(A, str(reportview.get()))

	def copy_of(self, report):
		frappe.db.delete("Report", {"name": "ZZ Copy"})
		row(
			"Report", "ZZ Copy", report_name="ZZ Copy", ref_doctype="ToDo", module="Desk", report_type="Custom Report",
			is_standard="No", reference_report=report,
		)
		return frappe.get_doc("Report", "ZZ Copy")

	def test_mailed_copy_of_a_payroll_report(self):
		"""The copy names a DocType and a module outside payroll."""
		self.report("select name, company from `tabSalary Slip` where name like 'ZZ-%%'")
		filters = {"from_date": "2026-01-01", "to_date": "2026-12-31"}
		for own_company in (True, False):
			if not own_company:
				frappe.db.delete("User Permission", {"name": self.permission.name})
				self.forget()
			for report in (QUERY_REPORT, "Salary Register", "Bank Remittance"):
				with self.subTest(f"{report}, Company permission: {own_company}"):
					self.assertRaises(
						frappe.PermissionError, self.copy_of(report).get_data, user=USER, filters=dict(filters)
					)

	def test_the_user_of_a_mailed_report_reaches_the_inner_report(self):
		"""Also when the outer report would not be known as a payroll report."""
		self.report("select name, company from `tabSalary Slip` where name like 'ZZ-%%'")
		with patch.object(payroll_scope.PayrollReportScope, "_payroll", property(lambda r: r.name == QUERY_REPORT)):
			self.assertRaises(frappe.PermissionError, self.copy_of(QUERY_REPORT).get_data, user=USER, filters={})
		self.assertIsNone(frappe.flags.payroll_report_user)

	def test_mail_with_the_rights_of_another_user(self):
		self.role("Report Manager")
		self.copy_of("Salary Register")
		frappe.set_user(USER)
		for report, user, refused in (
			("Salary Register", "Administrator", True),
			("ZZ Copy", "Administrator", True),
			("Salary Register", USER, False),
			("ToDo", "Administrator", False),
		):
			with self.subTest(f"{report} {user}"):
				doc = frappe.get_doc({
					"doctype": "Auto Email Report", "report": report, "user": user, "email_to": USER, "format": "CSV",
				})
				if refused:
					self.assertRaises(frappe.PermissionError, doc.run_method, "validate")
				else:
					payroll_scope.check_mailed_report(doc)

	def people_reports(self):
		"""Every report about employees that has its own query."""
		for name in frappe.get_all("Report", filters={"report_type": ["!=", "Report Builder"], "disabled": 0}, pluck="name"):
			if payroll_scope._is_people_report_name(name, run=True) and not payroll_scope._is_payroll_report_name(name):
				yield name

	def test_reports_about_employees(self):
		found = set(self.people_reports())
		self.assertTrue({"Monthly Attendance Sheet", "Employee Leave Balance", "Appraisal Overview", "Daily Timesheet Summary"} <= found)
		self.assertFalse(found & {"General Ledger", "Trial Balance", "Accounts Receivable", "Accounts Payable", "Employee Information"})
		for name in sorted(found):
			with self.subTest(name):
				report = frappe.get_doc("Report", name)
				frappe.set_user(USER)
				for company in (A, B, None):
					self.assertRaises(frappe.PermissionError, run, name, filters={"company": company})
				frappe.set_user("Administrator")
				self.assertRaises(frappe.PermissionError, report.get_data, user=USER, filters={"company": B})
				stored = frappe.get_doc({"doctype": "Prepared Report", "report_name": name})
				self.assertFalse(payroll_scope.prepared_report_has_permission(stored, "read", USER))
				self.assertTrue(payroll_scope.prepared_report_has_permission(stored, "read", "Administrator"))

	def test_accounting_report_that_lists_every_record_of_a_party_type(self):
		"""It would give the numbers and names of the employees of every Company, and the numbers of any other record."""
		name = "Trial Balance for Party"
		user = "zz-accounts@example.invalid"
		row("User", user, email=user, first_name="Synthetic", enabled=1, user_type="System User")
		row("Has Role", "zz-role-accounts", parent=user, parenttype="User", parentfield="roles", role="Accounts Manager")
		row("User Permission", "zz-accounts-perm", user=user, allow="Company", for_value=A, apply_to_all_doctypes=1)
		row("Fiscal Year", "ZZ-2026", year="ZZ-2026", year_start_date="2026-01-01", year_end_date="2026-12-31")
		period = {"company": A, "fiscal_year": "ZZ-2026", "from_date": "2026-01-01", "to_date": "2026-12-31", "show_zero_values": 1}
		self.copy_of(name)
		self.addCleanup(frappe.set_user, "Administrator")
		for party_type in ("Employee", " Employee", "employee", ["Employee"], "Salary Slip", "User", None):
			for report in (name, "ZZ Copy"):
				with self.subTest(f"{report} {party_type}"):
					frappe.set_user(user)
					filters = {**period, "party_type": party_type}
					self.assertRaises(frappe.PermissionError, run, report, filters=dict(filters))
					self.assertRaises(frappe.PermissionError, run, report, filters=frappe.as_json(filters))
					frappe.set_user("Administrator")
					self.assertRaises(frappe.PermissionError, frappe.get_doc("Report", name).get_data, user=user, filters=dict(filters))
		frappe.set_user(user)
		self.assertTrue(run(name, filters={**period, "party_type": "Customer"})["result"])
		for report, other, refused in ((name, "Administrator", True), ("ZZ Copy", "Administrator", True), (name, user, False), ("General Ledger", "Administrator", False)):
			with self.subTest(f"mailed {report} {other}"):
				doc = SimpleNamespace(report=report, user=other)
				if refused:
					self.assertRaises(frappe.PermissionError, payroll_scope.check_mailed_report, doc)
				else:
					payroll_scope.check_mailed_report(doc)
		frappe.set_user("Administrator")
		self.assertIn("ZZ-EMP-B", str(run(name, filters={**period, "party_type": "Employee"})["result"]))

	def test_a_written_report_about_employees_and_its_copy(self):
		self.report("select name as `Name:Data:120` from `tabEmployee` where name like 'ZZ-%%'")
		frappe.db.set_value("Report", QUERY_REPORT, {"ref_doctype": "Employee", "module": "Setup"})
		frappe.clear_document_cache("Report", QUERY_REPORT)
		self.assertRaises(frappe.PermissionError, self.run_as_user)
		self.copy_of(QUERY_REPORT)
		frappe.set_user(USER)
		self.assertRaises(frappe.PermissionError, run, "ZZ Copy", filters={})
		frappe.set_user("Administrator")
		self.assertEqual(len(run(QUERY_REPORT, filters={})["result"]), 2)

	def test_report_about_employees_mailed_with_the_rights_of_another_user(self):
		other = "zz-other@example.invalid"
		row("User", other, email=other, first_name="Synthetic", enabled=1, user_type="System User")
		for name in ("Employee Information", "Monthly Attendance Sheet", "General Ledger"):
			with self.subTest(name):
				doc = SimpleNamespace(report=name, user=other)
				frappe.set_user(USER)
				if name == "General Ledger":
					payroll_scope.check_mailed_report(doc)
				else:
					self.assertRaises(frappe.PermissionError, payroll_scope.check_mailed_report, doc)
				doc.user = USER
				payroll_scope.check_mailed_report(doc)
				frappe.set_user("Administrator")

	def test_rows_inside_a_foreign_salary_slip(self):
		from frappe.desk import reportview

		for key in "AB":
			row("Salary Detail", f"ZZ-{key}", parent=f"ZZ-{key}", parenttype="Salary Slip", parentfield="earnings", amount=1, idx=1)
		frappe.set_user(USER)
		found = frappe.get_list("Salary Detail", parent_doctype="Salary Slip", fields=["name", "parent"], limit=0)
		self.assertEqual({r.name for r in found if r.name.startswith("ZZ-")}, {"ZZ-A"})
		fields = '["`tabSalary Detail`.`name`", "`tabSalary Detail`.`parent`"]'
		form = {"doctype": "Salary Detail", "parent_doctype": "Salary Slip", "fields": fields, "start": 0, "page_length": 500}
		with patch.object(frappe.local, "form_dict", frappe._dict(form)):
			found = str(reportview.get())
		self.assertIn("ZZ-A", found)
		self.assertNotIn("ZZ-B", found)

	def test_switched_off_and_prepared_reports(self):
		frappe.set_user(USER)
		self.assertRaises(frappe.PermissionError, run, "Bank Remittance", filters={"company": A})
		stored = frappe.get_doc({"doctype": "Prepared Report", "report_name": "Salary Register"})
		self.assertRaises(frappe.PermissionError, stored.insert, ignore_permissions=True)

	def test_a_circle_of_saved_copies_ends(self):
		for name, other in (("ZZ Circle 1", "ZZ Circle 2"), ("ZZ Circle 2", "ZZ Circle 1")):
			row("Report", name, report_name=name, ref_doctype="ToDo", module="Desk", report_type="Custom Report", reference_report=other)
		self.assertFalse(payroll_scope._is_payroll_report_name("ZZ Circle 1"))

	def test_reports_that_read_salary_records_are_payroll_reports(self):
		"""Looks into the files of all standard reports outside the payroll modules."""
		import re
		from pathlib import Path

		tables = "|".join(d for d in (*ENABLED_DOCTYPES, *DISABLED_DOCTYPES) if d not in ("Employee Type", "Payroll Settings"))
		pattern = re.compile(rf"""(?:tab|["'])(?:{tables})(?:`|["'])""")
		open_reports = set()
		for app in frappe.get_installed_apps():
			folder = Path(frappe.get_app_path(app))
			for path in (*folder.glob("*/report/*/*.py"), *folder.glob("*/report/*/*.json")):
				if path.name.startswith("test_") or not pattern.search(path.read_text(encoding="utf-8")):
					continue
				found = frappe.db.get_value("Report", {"name": ["like", path.parent.name.replace("_", "%")]}, ["name", "module", "ref_doctype"])
				if found and not payroll_scope.is_payroll_report(*found):
					open_reports.add(found[0])
		self.assertEqual(open_reports - NO_SALARY_DATA, set())


class TestRecorder(SiteCase):
	def test_protected_field_in_a_real_save(self):
		"""User.save() from start to end by the account itself. The framework lets an account edit its own record through a share."""
		frappe.get_doc("User", USER).share_with_self()
		frappe.set_user(USER)
		doc = frappe.get_doc("User", USER)
		doc.append("roles", {"role": "System Manager"})
		doc.bio = "changed"
		doc.save()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("User", USER, "bio"), "changed")
		self.assertEqual(frappe.get_all("Has Role", filters={"parent": USER}, pluck="role"), ["HR Manager"])
		rows = frappe.get_all(
			"Activity Log", filters={"user": USER, "reference_name": USER}, fields=["subject", "content", "full_name"]
		)
		self.assertEqual([r.subject for r in rows], [f"{payroll_audit.PROTECTED_FIELDS}: roles"])
		self.assertNotIn("System Manager", str(rows))

	def test_protected_number_in_a_real_save(self):
		frappe.get_doc("User", USER).share_with_self()
		frappe.set_user(USER)
		doc = frappe.get_doc("User", USER)
		doc.login_after = 17
		doc.save()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("User", USER, "login_after"))
		rows = frappe.get_all("Activity Log", filters={"user": USER, "reference_name": USER}, pluck="subject")
		self.assertEqual(rows, [f"{payroll_audit.PROTECTED_FIELDS}: login_after"])

	def test_unfinished_sign_in_in_the_real_database(self):
		manager = "zz-manager@example.invalid"
		row("User", manager, email=manager, first_name="Synthetic", enabled=1, user_type="System User")
		row("Has Role", "zz-role-manager", parent=manager, parenttype="User", parentfield="roles", role="System Manager")
		started = add_to_date(now_datetime(), seconds=-payroll_audit.WAIT_SECONDS - 60)
		for name, status in (("ZZ-OPEN", None), ("ZZ-TAKEN", "Closed")):
			row("Activity Log", name, user=USER, subject=payroll_audit.PASSWORD_STEP, status=status)
			frappe.db.set_value("Activity Log", name, "creation", started, update_modified=False)
		# a commit would keep the synthetic rows
		with patch.object(frappe, "sendmail") as mail, patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback"):
			payroll_audit.alert_unfinished_sign_ins()
			payroll_audit.alert_unfinished_sign_ins()
		sent = [c.kwargs["message"] for c in mail.call_args_list if USER in c.kwargs["message"]]
		self.assertEqual(len(sent), 1)
		self.assertIn(manager, mail.call_args_list[0].kwargs["recipients"])
		self.assertEqual(frappe.db.get_value("Activity Log", "ZZ-OPEN", "status"), "Closed")

	def test_error_row_holds_no_request_value(self):
		"""frappe.log_error adds the request to the row, and a saved User record in it can hold a new password."""
		request = SimpleNamespace(method="POST", path="/", referrer=None)
		form = frappe._dict(doc='{"new_password": "synthetic-password"}')
		with patch.object(frappe.local, "request", request, create=True), patch.object(frappe.local, "form_dict", form):
			payroll_audit._not_recorded(payroll_audit.PROTECTED_FIELDS, USER, ValueError("synthetic-password"))
		found = frappe.get_all("Error Log", filters={"method": payroll_audit.NOT_RECORDED}, fields=["*"], limit=1)
		self.assertTrue(found)
		self.assertIn("ValueError", found[0].error)
		self.assertNotIn("synthetic-password", str(found))

	def test_password_in_a_real_save_when_the_record_fails(self):
		"""A User record is saved with a new password and a protected change, and the Activity Log refuses the row."""
		secret = "Synthetic-pass-phrase-4471"
		frappe.get_doc("User", USER).share_with_self()
		frappe.set_user(USER)
		doc = frappe.get_doc("User", USER)
		doc.login_after = 17
		doc.new_password = secret
		request = SimpleNamespace(method="POST", path="/", referrer=None)
		form = frappe._dict(doc=frappe.as_json({"doctype": "User", "name": USER, "new_password": secret}))
		with (
			patch.object(payroll_audit, "_write", side_effect=ValueError(secret)),
			patch.object(frappe.local, "request", request, create=True),
			patch.object(frappe.local, "form_dict", form),
		):
			doc.save()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("User", USER, "login_after"))
		self.assertTrue(frappe.db.exists("Error Log", {"method": payroll_audit.NOT_RECORDED}))
		for doctype in ("Error Log", "Activity Log", "Version", "Comment"):
			self.assertNotIn(secret, str(frappe.get_all(doctype, fields=["*"], limit=20, order_by="creation desc")))

	def test_nothing_can_be_written_at_all(self):
		"""The Activity Log, the Error Log and the log file all fail. The save goes on, and the protected change stays undone."""
		frappe.get_doc("User", USER).share_with_self()
		real = frappe.get_doc

		def get_doc(*args, **kwargs):
			if args and isinstance(args[0], dict) and args[0].get("doctype") in ("Activity Log", "Error Log"):
				raise OSError
			return real(*args, **kwargs)

		frappe.set_user(USER)
		doc = frappe.get_doc("User", USER)
		doc.login_after = 17
		doc.bio = "changed"
		with patch.object(frappe, "get_doc", get_doc), patch.object(frappe, "logger", side_effect=OSError):
			doc.save()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("User", USER, ["login_after", "bio"]), (0, "changed"))
