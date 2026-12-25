"""What is switched on for the first live payroll. TEST LIST for mb-f.localhost only, not an approved production list.

Everything else in the payroll modules is switched off by za_local.payroll_scope, on the server, for every user of the Desk and the API:
- a payroll report that is not in ENABLED_REPORTS cannot be run, exported, printed, prepared or read, also not through a saved copy of it.
  A saved copy of an enabled report can be opened in the Desk, where it runs the enabled report itself. It cannot be e-mailed;
- a DocType in DISABLED_DOCTYPES cannot be opened, created, changed, listed, counted or searched. Administrator (named break-glass account) is exempt here.
Payroll code that reads these tables itself is not affected.
"""

PAYROLL_MODULES = ("Payroll", "SA Payroll")

# Reports outside the payroll modules that read salary records.
OTHER_PAYROLL_REPORTS = ("Project Profitability", "Eea2 Income Differentials")

ENABLED_REPORTS = ("Salary Register", "EMP201 Report")

# Accounting reports that list the names of all records of the DocType that is asked for as the party type, without asking for permission.
# A payroll user may run them only for these party types, not for employees or payroll records.
PARTY_LIST_REPORTS = ("Trial Balance for Party",)
OPEN_PARTY_TYPES = ("Customer", "Supplier", "Shareholder")

ENABLED_DOCTYPES = (
	"Additional Salary",
	"Income Tax Slab",
	"Payroll Entry",
	"Payroll Period",
	"Payroll Settings",
	"Salary Component",
	"Salary Slip",
	"Salary Structure",
	"Salary Structure Assignment",
	"EMP201 Submission",
	"EMP501 Reconciliation",
	"ETI Slab",
	"Employee ETI Log",
	"Employee Payroll Frequency",
	"Employee Type",
	"IRP5 Certificate",
	"SARS Payroll Code",
	"Tax Directive",
	"Tax Rebates and Medical Tax Credit",
)

DISABLED_DOCTYPES = (
	"Arrear",
	"Bulk Salary Structure Assignment",
	"Employee Benefit Application",
	"Employee Benefit Claim",
	"Employee Benefit Ledger",
	"Employee Incentive",
	"Employee Other Income",
	"Employee Tax Exemption Category",
	"Employee Tax Exemption Declaration",
	"Employee Tax Exemption Proof Submission",
	"Employee Tax Exemption Sub Category",
	"Gratuity",
	"Gratuity Rule",
	"Payroll Correction",
	"Retention Bonus",
	"Salary Withholding",
	"Bursary Benefit",
	"Cellphone Benefit",
	"Company Car Benefit",
	"Employee Final Settlement",
	"Employee Private Benefit",
	"Fringe Benefit",
	"Fuel Card Benefit",
	"Housing Benefit",
	"Leave Encashment Sa",
	"Low Interest Loan Benefit",
	"Payroll Payment Batch",
	"Retirement Fund",
	"Sars Vehicle Emissions Rate",
	"Travel Allowance Rate",
	"Uif U19 Declaration",
)

# Records that belong to one Company. A payroll user sees a record only if its Company is one of the user's Companies.
# The value is the field that holds the Company, or the Employee whose Company counts.
# EMP501 Reconciliation is not here: emp501_company_scope.py already does this for it.
COMPANY_FIELD = {
	"Employee": "company",
	"Salary Slip": "company",
	"Payroll Entry": "company",
	"Payroll Period": "company",
	"EMP201 Submission": "company",
	"IRP5 Certificate": "company",
	"Tax Directive": "company",
	"Salary Structure": "company",
	"Salary Structure Assignment": "company",
	"Additional Salary": "company",
	"Employee ETI Log": "employee",
}

# Tax tables. The Company field is optional and an empty one means that the table is for every Company.
SHARED_DOCTYPES = ("Income Tax Slab",)

RECORD_DOCTYPES = (*COMPANY_FIELD, *SHARED_DOCTYPES)

# DocTypes in these modules, and every other DocType with a field "employee", hold records about people. For a payroll user they are limited
# to the Companies of the user too. A record that names neither a Company nor an Employee stays as the framework decides.
PEOPLE_MODULES = (*PAYROLL_MODULES, "HR", "SA Labour", "SA COIDA")

# Functions of HRMS and Frappe that read payroll records or employees without asking for permission, and what takes their place.
OPEN_FUNCTIONS = {
	"hrms.payroll.doctype.payroll_entry.payroll_entry.get_payroll_entries_for_jv": "za_local.payroll_scope.payroll_entries_for_journal",
	"hrms.payroll.doctype.payroll_entry.payroll_entry.employee_query": "za_local.payroll_scope.employees_for_payroll",
	"hrms.hr.doctype.department_approver.department_approver.get_approvers": "za_local.payroll_scope.approvers_for_employee",
	"hrms.hr.doctype.employee_referral.employee_referral.create_additional_salary": "za_local.payroll_scope.additional_salary_for_referral",
	"frappe.desk.doctype.tag.tag.get_tagged_docs": "za_local.payroll_scope.tagged_records",
}

# DocTypes that hold a name or a title of another record, with the two fields that lead to it.
REFERENCES = {
	"File": ("attached_to_doctype", "attached_to_name"),
	"Tag Link": ("document_type", "document_name"),
	"Auto Repeat": ("reference_doctype", "reference_document"),
}
