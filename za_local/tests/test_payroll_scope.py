"""Unit tests for the pure helpers of za_local.payroll_scope and the lists in za_local.payroll_release (no site data needed)."""

import unittest

from za_local.payroll_release import DISABLED_DOCTYPES, ENABLED_DOCTYPES, ENABLED_REPORTS, RECORD_DOCTYPES
from za_local.payroll_scope import choose_company, foreign_rows, is_payroll_report, record_allowed


class TestPayrollScope(unittest.TestCase):
	def test_no_company_permission_is_refused(self):
		for asked in (None, "", "Co A"):
			self.assertEqual(choose_company(asked, []), (None, "no permission"))

	def test_missing_company(self):
		self.assertEqual(choose_company(None, ["Co A"]), ("Co A", None))
		self.assertEqual(choose_company("", ["Co A", "Co B"]), (None, "choose"))

	def test_only_an_exact_permitted_name(self):
		self.assertEqual(choose_company("Co A", ["Co A"]), ("Co A", None))
		for asked in ("Co B", "co a", "Co A ", "%", ["in", ["Co A", "Co B"]], ["Co A"], {"a": 1}, 1, True):
			self.assertEqual(choose_company(asked, ["Co A"]), (None, "not allowed"))

	def test_foreign_rows(self):
		cols = [{"fieldname": "name"}, {"fieldname": "company"}]
		self.assertEqual(foreign_rows(cols, [{"company": "Co A"}], ["Co A"]), 0)
		self.assertEqual(foreign_rows(cols, [{"company": "Co B"}, {"company": None}, {"name": 1}], ["Co A"]), 3)
		self.assertEqual(foreign_rows(cols, [["x", "Co B"], ["y", "Co A"]], ["Co A"]), 1)

	def test_foreign_rows_with_text_columns(self):
		"""The column forms that the framework accepts from query reports and older reports."""
		for column in (
			"company",
			"Company",
			"COMPANY",
			"Company:Link/Company:120",
			"Company:Link/Company",
			"Employer:Link/Company:120",
			{"label": "Company"},
			{"label": "Employer", "fieldname": "employer", "fieldtype": "Link", "options": "Company"},
			{"label": "Firma", "fieldname": "Company"},
		):
			for columns, at in ((["Name:Data:100", column], 1), ([column, "Name:Data:100"], 0)):
				own, foreign = ["x", "x"], ["x", "x"]
				own[at], foreign[at] = "Co A", "Co B"
				self.assertEqual(foreign_rows(columns, [own], ["Co A"]), 0, column)
				self.assertEqual(foreign_rows(columns, [own, foreign], ["Co A"]), 1, column)
				self.assertEqual(foreign_rows(columns, [[]], ["Co A"]), 1, column)

	def test_rows_are_refused_without_a_company_column(self):
		self.assertEqual(foreign_rows(["Name:Data:100"], [["Co A"], ["x"]], ["Co A"]), 2)
		self.assertEqual(foreign_rows(["Name:Data:100"], [], ["Co A"]), 0)

	def test_an_empty_row_is_refused_with_a_company_column(self):
		self.assertEqual(foreign_rows([{"fieldname": "company"}], [{}], ["Co A"]), 1)
		self.assertEqual(foreign_rows(["Company:Link/Company:120"], [{"company": "Co A"}, {}], ["Co A"]), 1)

	def test_an_empty_row_is_refused_without_a_company_column(self):
		self.assertEqual(foreign_rows(["Name:Data:100"], [{}], ["Co A"]), 1)
		self.assertEqual(foreign_rows([], [{}], ["Co A"]), 1)

	def test_every_company_column_counts(self):
		cols = ["Company:Link/Company", "Paid By:Link/Company"]
		self.assertEqual(foreign_rows(cols, [["Co A", "Co B"], ["Co A", "Co A"]], ["Co A"]), 1)

	def test_record_allowed(self):
		self.assertTrue(record_allowed("Salary Slip", "Co A", ["Co A"]))
		for company, allowed in (("Co B", ["Co A"]), (None, ["Co A"]), ("", ["Co A"]), ("Co A", []), (None, [])):
			self.assertFalse(record_allowed("Salary Slip", company, allowed))
		self.assertTrue(record_allowed("Income Tax Slab", None, ["Co A"]))
		self.assertFalse(record_allowed("Income Tax Slab", "Co B", ["Co A"]))
		self.assertFalse(record_allowed("Income Tax Slab", None, []))

	def test_payroll_reports(self):
		self.assertTrue(is_payroll_report("Bank Remittance", "Payroll", "Payroll Entry"))
		self.assertTrue(is_payroll_report("My copy", "Custom", "Salary Slip"))
		self.assertTrue(is_payroll_report("Project Profitability", "HR", "Timesheet"))
		self.assertFalse(is_payroll_report("General Ledger", "Accounts", "GL Entry"))

	def test_lists(self):
		self.assertEqual(ENABLED_REPORTS, ("Salary Register", "EMP201 Report"))
		self.assertFalse(set(ENABLED_DOCTYPES) & set(DISABLED_DOCTYPES))
		self.assertFalse(set(RECORD_DOCTYPES) & set(DISABLED_DOCTYPES))
