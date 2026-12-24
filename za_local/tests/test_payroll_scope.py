"""Unit tests for the pure helpers of za_local.payroll_scope and the lists in za_local.payroll_release (no site data needed)."""

import unittest

from za_local.payroll_release import DISABLED_DOCTYPES, ENABLED_DOCTYPES, ENABLED_REPORTS, RECORD_DOCTYPES
from za_local.payroll_scope import choose_company, foreign_rows, is_payroll_report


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
		self.assertEqual(foreign_rows(cols, [{"company": "Co A"}, {}], ["Co A"]), 0)
		self.assertEqual(foreign_rows(cols, [{"company": "Co B"}, {"company": None}, {"name": 1}], ["Co A"]), 3)
		self.assertEqual(foreign_rows(cols, [["x", "Co B"], ["y", "Co A"]], ["Co A"]), 1)
		self.assertEqual(foreign_rows(["Name:Data:100"], [["Co B"]], ["Co A"]), 0)

	def test_payroll_reports(self):
		self.assertTrue(is_payroll_report("Bank Remittance", "Payroll", "Payroll Entry"))
		self.assertTrue(is_payroll_report("My copy", "Custom", "Salary Slip"))
		self.assertTrue(is_payroll_report("Project Profitability", "HR", "Timesheet"))
		self.assertFalse(is_payroll_report("General Ledger", "Accounts", "GL Entry"))

	def test_lists(self):
		self.assertEqual(ENABLED_REPORTS, ("Salary Register", "EMP201 Report"))
		self.assertFalse(set(ENABLED_DOCTYPES) & set(DISABLED_DOCTYPES))
		self.assertFalse(set(RECORD_DOCTYPES) & set(DISABLED_DOCTYPES))
