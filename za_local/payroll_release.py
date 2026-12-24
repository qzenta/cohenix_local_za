"""What is switched on for the first live payroll. TEST LIST for mb-f.localhost only, not an approved production list.

Everything else in the payroll modules is switched off by za_local.payroll_scope, on the server, for every user of the Desk and the API:
- a payroll report that is not in ENABLED_REPORTS cannot be run, exported, printed, prepared or read, also not through a saved copy of it;
- a DocType in DISABLED_DOCTYPES cannot be opened, created, changed, listed, counted or searched. Administrator (named break-glass account) is exempt here.
Payroll code that reads these tables itself is not affected.
"""

PAYROLL_MODULES = ("Payroll", "SA Payroll")

# Reports outside the payroll modules that read salary records.
OTHER_PAYROLL_REPORTS = ("Project Profitability", "Eea2 Income Differentials")

ENABLED_REPORTS = ("Salary Register", "EMP201 Report")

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

# A payroll user with no Company permission is refused these records.
RECORD_DOCTYPES = (
	"Employee",
	"Salary Slip",
	"Payroll Entry",
	"EMP201 Submission",
	"Salary Structure",
	"Salary Structure Assignment",
	"Additional Salary",
)
