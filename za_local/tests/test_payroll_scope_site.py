"""Tests of za_local.payroll_scope and za_local.payroll_audit through the real framework and database, without mocks of either.

Synthetic data only. The rows are written directly, because these tests are about who may see a row, not about how payroll makes one.
Everything is rolled back.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.desk.query_report import run

from za_local import payroll_audit, payroll_scope
from za_local.payroll_release import (
	COMPANY_FIELD,
	DISABLED_DOCTYPES,
	ENABLED_DOCTYPES,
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


class TestGivingAccess(SiteCase):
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
		return frappe.get_doc(
			{"doctype": "DocShare", "share_doctype": doctype, "share_name": name, "read": 1, **values}
		).insert(ignore_permissions=True)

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
			for path in Path(frappe.get_app_path(app)).glob("*/report/*/*.py"):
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
