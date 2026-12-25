"""Company control for payroll users, payroll reports and switched-off payroll DocTypes.

TEST IMPLEMENTATION for mb-f.localhost only (Governance ruling of 24 Dec 2026, CS-5). Not merged, not released.

At the pinned Frappe version a user with no User Permission at all is not restricted to any Company, and reports that read tables directly
pass by the record permissions. Five parts close that. Every part can only refuse.

1. Giving access. Saving an enabled User is refused if it would hold a payroll role without a Company permission. Removing or narrowing the
   last Company permission is refused while such a role is held. A disabled account may be saved, enabling it again is checked.
2. Records. For the DocTypes in RECORD_DOCTYPES (payroll_release.py) a payroll user is refused every record of another Company and every
   record without a Company, and with no Company permission gets no record at all. Payroll records cannot be shared, because a share would
   pass by these checks. EMP501 Reconciliation keeps its own rule for shares (emp501_company_scope.py).
   Other records about people (leave, attendance, claims and so on) of another Company are refused to a payroll user as well. They can be
   shared, because HRMS shares them with an approver, but not with everyone and not with a payroll user who may not use their Company.
   The same holds for a contract or a payment whose party is an Employee, for stored reports about employees, and for what holds the name
   of such a record: files, tags and repeat rules (REFERENCES).
   What is saved counts as well as what the user hands in, so a record cannot be opened by changing what it names.
   Both kinds are refused too if they newly name a record of another Company, for example an Employee in a table of a payroll entry.
3. Reports. A payroll report runs only if it is switched on (payroll_release.py) and only for one Company that the user may use:
   - no Company permission: refused;
   - a Company outside the user's Company permissions, or a Company filter that is not one plain name: refused;
   - no Company asked for: the user's only Company is filled in, and with more than one the user must choose;
   - an e-mailed report runs with the rights of the user that it names, and only Administrator may name another user than himself. This
     holds for reports about employees too;
   - a result row of another Company or with no Company, or a result without a Company column: the whole answer is refused.
   The checks sit in the Report class, so every caller passes them: the report page, the API, export, dashboards and e-mailed reports.
   Payroll reports are never stored as prepared reports, because a stored result would outlive a change of the user's Company.
   Reports about employees that have their own query (leave, attendance, employment equity and so on) do not ask for the record
   permissions. They are switched off for payroll users. Reports made with the Report Builder do ask, and stay.
   An accounting report that lists every record of a chosen party type (PARTY_LIST_REPORTS) is refused to payroll users for employees and
   for every other type that is not in OPEN_PARTY_TYPES.
4. Switched-off DocTypes. Records are refused and lists are empty for everyone except Administrator.
5. Functions of HRMS and Frappe that ask for no permission (OPEN_FUNCTIONS). They are replaced by ones that do, for search boxes and for direct calls.

A Company permission counts only if it applies to all DocTypes. The only exempt account is Administrator, and a switched-off report is
refused to Administrator too.
Limits: code that is run on the server with permissions ignored passes by, and so does a direct database change. A share that was saved
before this control was installed still counts, so there must be none (payroll_shares). So does the share of a record whose Company changes
later. The framework asks no hook when it is asked about a
DocType as a whole, so a menu or a button can still show for a switched-off DocType. Its records stay refused. A report that a developer or
a Script Manager writes is trusted code: it is only known as a payroll report by its module, its DocType or the lists in payroll_release.py.
The list and report views of a DocType in the Desk are not reports in this sense. They need the report or export right of the role on that
DocType and pass part 2 and part 4. The framework can remove User Permissions in bulk without asking part 1; the user is then refused by 2 and 3.
"""

import json

import frappe
from frappe import _
from frappe.desk.query_report import get_column_as_dict

from za_local.payroll_release import (
	COMPANY_FIELD,
	DISABLED_DOCTYPES,
	ENABLED_DOCTYPES,
	ENABLED_REPORTS,
	OPEN_FUNCTIONS,
	OPEN_PARTY_TYPES,
	OTHER_PAYROLL_REPORTS,
	PARTY_LIST_REPORTS,
	PAYROLL_MODULES,
	PEOPLE_MODULES,
	RECORD_DOCTYPES,
	REFERENCES,
	SHARED_DOCTYPES,
)

PAYROLL_ROLES = frozenset({"Payroll Manager", "Accounts Manager", "Accounts User", "HR Manager", "HR User", "Payroll User"})
BREAK_GLASS = frozenset({"Administrator"})
# A Company permission that also names one DocType is limited to it by the framework, whatever the box says.
FOR_ALL = {
	"allow": "Company",
	"for_value": ["is", "set"],
	"apply_to_all_doctypes": 1,
	"applicable_for": ["is", "not set"],
}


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


def company_columns(columns):
	"""[(position, fieldname)] of the Company columns. Columns are read the way the framework reads them, text columns included."""
	out = []
	for at, column in enumerate(columns or []):
		column = get_column_as_dict(column)
		names = (column.get("fieldname"), column.get("label"), column.get("options"))
		if any(isinstance(n, str) and n.strip().casefold() == "company" for n in names):
			out.append((at, column["fieldname"]))
	return out


def foreign_rows(columns, rows, allowed):
	"""Number of result rows that are not proven to belong to an allowed Company. Without a Company column that is every row."""
	at = company_columns(columns)
	n = 0
	for row in rows or []:
		if isinstance(row, dict):
			n += not at or any(row.get(name) not in allowed for _, name in at)
		else:
			n += not at or any(len(row) <= i or row[i] not in allowed for i, _ in at)
	return n


def record_allowed(doctype, company, allowed):
	"""True if a payroll user with the Companies in allowed may use a record of this Company."""
	if not allowed:
		return False
	return company in allowed or (not company and doctype in SHARED_DOCTYPES)


# ---------------------------------------------------------------------------
# Who may use which Company
# ---------------------------------------------------------------------------


def has_company(user, but_not=None):
	"""True if the user holds a Company permission that applies to all DocTypes, leaving out the record named but_not."""
	f = {"user": user, **FOR_ALL}
	if but_not:
		f["name"] = ["!=", but_not]
	return bool(frappe.db.exists("User Permission", f))


def allowed_companies(user, but_not=""):
	return sorted(
		set(
			frappe.get_all(
				"User Permission",
				filters={"user": user, "name": ["!=", but_not], **FOR_ALL},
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
	if held and not held_and_active(doc.name):
		_check_shares(doc.name, allowed_companies(doc.name))


def _refuse_removal(user):
	frappe.throw(
		_("This is the last Company permission of {0}, who holds a payroll role. Remove the payroll role first.").format(user),
		frappe.PermissionError,
		title=_("Company permission needed"),
	)


def check_user_permission_change(doc, method=None):
	if doc.is_new():
		return
	old = frappe.db.get_value("User Permission", doc.name, ["user", "allow", "apply_to_all_doctypes", "applicable_for"], as_dict=True)
	if not old or old.allow != "Company" or not old.apply_to_all_doctypes or old.applicable_for or not held_and_active(old.user):
		return
	still = (
		doc.user == old.user
		and doc.allow == "Company"
		and doc.for_value
		and doc.apply_to_all_doctypes
		and not doc.applicable_for
	)
	if not still and not has_company(old.user, but_not=doc.name):
		_refuse_removal(old.user)
	_check_shares(old.user, allowed_companies(old.user, but_not=doc.name) + ([doc.for_value] if still else []))


def check_user_permission_removal(doc, method=None):
	if doc.allow != "Company" or not held_and_active(doc.user):
		return
	if not has_company(doc.user, but_not=doc.name):
		_refuse_removal(doc.user)
	_check_shares(doc.user, allowed_companies(doc.user, but_not=doc.name))


# ---------------------------------------------------------------------------
# 2. Records, and 4. switched-off DocTypes (has_permission and permission_query_conditions)
# ---------------------------------------------------------------------------


def scoped(user):
	return user not in BREAK_GLASS and bool(PAYROLL_ROLES & set(frappe.get_roles(user)))


def companies_of(doc):
	"""Every Company that the user must be allowed to use for this record: as it is saved, and as it is handed in now."""
	field = COMPANY_FIELD.get(doc.doctype, "company")
	has_employee = doc.doctype != "Employee" and doc.meta.has_field("employee")
	employee = doc.get("employee") if has_employee else None
	fields = [f for f in ("company", "employee") if f == field or (f == "employee" and has_employee)]
	saved = frappe.db.get_value(doc.doctype, doc.name, fields, as_dict=True) if doc.name else None
	found = []
	if field == "company":
		if saved:
			found.append(saved.company)
		if saved or not employee or doc.get("company"):
			# a new record may name only the Employee, the framework fills in the Company after this check
			found.append(doc.get("company"))
	elif saved:
		found.append(frappe.db.get_value("Employee", saved.employee, "company"))
	if employee and not (saved and field == "company" and saved.employee == employee):
		# The payroll code reads the salary of the Employee whatever Company the record names, so both must be allowed.
		# A saved record keeps its own Company when the Employee moves to another one later.
		found.append(frappe.db.get_value("Employee", employee, "company"))
	return found or [None]


def has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if not scoped(user):
		return True
	allowed = allowed_companies(user)
	return all(record_allowed(doc.doctype, company, allowed) for company in companies_of(doc)) and not foreign_links(doc, allowed)


def query_conditions(user=None, doctype=None):
	user = user or frappe.session.user
	if not scoped(user):
		return ""
	allowed = allowed_companies(user)
	if not allowed or doctype not in RECORD_DOCTYPES:
		return "1 = 0"
	names = ", ".join(frappe.db.escape(c, percent=False) for c in allowed)
	if COMPANY_FIELD.get(doctype) == "employee":
		return f"`tab{doctype}`.`employee` in (select `name` from `tabEmployee` where `company` in ({names}))"
	condition = f"`tab{doctype}`.`company` in ({names})"
	if doctype in SHARED_DOCTYPES:
		condition = f"({condition} or ifnull(`tab{doctype}`.`company`, '') = '')"
	return condition


def people_fields(doctype):
	"""(has a Company, fields that name the Employee) for the other DocTypes that hold records about people, else (False, [])."""
	if doctype in RECORD_DOCTYPES or doctype in DISABLED_DOCTYPES:
		return False, []  # these have a stricter rule
	meta = frappe.get_meta(doctype)
	employee = [
		df.fieldname
		for df in meta.get("fields", {"fieldtype": "Link", "options": "Employee"})
		if df.fieldname == "employee" or meta.module in PEOPLE_MODULES
	]
	if meta.module not in PEOPLE_MODULES and "employee" not in employee:
		return False, []
	company = meta.get_field("company")
	return bool(company and company.fieldtype == "Link" and company.options == "Company"), employee


def party_field(doctype):
	"""The field that can name an Employee as the party, for example of a contract or a payment."""
	meta = frappe.get_meta(doctype)
	return next((df.fieldname for df in meta.get("fields", {"fieldtype": "Dynamic Link", "options": "party_type"})), None)


def people_has_permission(doc, ptype=None, user=None):
	"""has_permission hook for every DocType. Refuses a payroll user a record about people of a Company the user may not use."""
	user = user or frappe.session.user
	if not scoped(user):
		return True
	allowed = allowed_companies(user)
	if not people_record_allowed(doc, allowed) or _company_was_changed(doc, allowed):
		return False
	# records of payroll are looked at in has_permission
	checked = doc.meta.module in PEOPLE_MODULES or any(people_fields(doc.doctype))
	return not checked or doc.doctype in RECORD_DOCTYPES or not foreign_links(doc, allowed)


# accounting records that can hold payroll amounts, besides those that can name an Employee as the party
PAYROLL_VOUCHERS = ("Journal Entry", "Advance Payment Ledger Entry", "Unreconcile Payment", "Repost Payment Ledger")


def _company_was_changed(doc, allowed):
	"""A saved accounting record, for example a payroll journal, that is handed in with another Company than it has.

	The framework looks only at the Company that is handed in. All other DocTypes stay with the framework.
	"""
	if not doc.name or not (doc.doctype in PAYROLL_VOUCHERS or party_field(doc.doctype)) or not doc.meta.has_field("company"):
		return False
	saved = frappe.db.get_value(doc.doctype, doc.name, "company")
	return bool(saved and saved != doc.get("company") and saved not in allowed)


def _links(doc):
	"""{(DocType, name)} of every payroll record and record about people that the record names, also in the rows of its tables."""
	found = set()
	rows = [doc, *(row for table in doc.meta.get_table_fields() for row in doc.get(table.fieldname) or [])]
	for row in rows:
		for df in frappe.get_meta(row.doctype).get("fields", {"fieldtype": ["in", ["Link", "Dynamic Link"]]}):
			target = df.options if df.fieldtype == "Link" else row.get(df.options)
			if target and row.get(df.fieldname) and (target in COMPANY_FIELD or any(people_fields(target)) or party_field(target)):
				found.add((target, row.get(df.fieldname)))
	return found


def _companies_of_names(doctype, names):
	"""{name: set of Companies} of saved records. None stands for a payroll record or an Employee without a Company."""
	if doctype in COMPANY_FIELD:
		company, employee, party = COMPANY_FIELD[doctype] == "company", [f for f in [COMPANY_FIELD[doctype]] if f != "company"], None
	else:
		(company, employee), party = people_fields(doctype), party_field(doctype)
	fields = ["name", *(["company"] if company else []), *employee, *(["party_type", party] if party else [])]
	found = {}
	for row in frappe.get_all(doctype, filters={"name": ["in", names]}, fields=fields):
		people = [row[field] for field in employee] + ([row[party]] if party and row.party_type == "Employee" else [])
		found[row.name] = {frappe.db.get_value("Employee", name, "company") or None for name in people if name}
		if company and (row.company or doctype in COMPANY_FIELD):
			found[row.name].add(row.company or None)
	return found


def foreign_links(doc, allowed):
	"""Links to records of another Company that the saved record does not have yet.

	Functions of a record work with what the user hands in, for example the employees in the table of a payroll entry. What is saved
	already stays, because an Employee can move to another Company later.
	"""
	links = _links(doc)
	foreign = set()
	for target in {target for target, _name in links}:
		companies = _companies_of_names(target, [name for t, name in links if t == target])
		foreign |= {(target, name) for name, found in companies.items() if not found <= set(allowed)}
	if foreign and doc.name and frappe.db.exists(doc.doctype, doc.name):
		foreign -= _links(frappe.get_doc(doc.doctype, doc.name))
	return foreign


def people_record_allowed(doc, allowed):
	"""A record without a Company stays as the framework decides. An Employee without a Company is nobody's and is refused."""
	company, employee = people_fields(doc.doctype)
	party = party_field(doc.doctype)
	if not (company or employee or party):
		return True
	fields = [*(["company"] if company else []), *employee, *(["party_type", party] if party else [])]
	# as it is saved, and as it is handed in now
	saved = frappe.db.get_value(doc.doctype, doc.name, fields, as_dict=True) if doc.name and not doc.meta.issingle else None
	for values in filter(None, (saved, doc)):
		people = [values.get(field) for field in employee]
		if party and values.get("party_type") == "Employee":
			people.append(values.get(party))
		if company and values.get("company") and values.get("company") not in allowed:
			return False
		if any(frappe.db.get_value("Employee", name, "company") not in allowed for name in people if name):
			return False
	return True


def people_query_conditions(user=None, doctype=None):
	"""permission_query_conditions hook for every DocType, with the same rule for lists."""
	user = user or frappe.session.user
	if not doctype or not scoped(user):
		return ""
	company, employee = people_fields(doctype)
	party = party_field(doctype)
	if not (company or employee or party) or frappe.get_meta(doctype).get("is_virtual"):
		return ""
	names = ", ".join(frappe.db.escape(c, percent=False) for c in allowed_companies(user)) or "NULL"
	conditions = [f"ifnull(`tab{doctype}`.`company`, '') in ('', {names})"] if company else []
	conditions += [
		f"(ifnull(`tab{doctype}`.`{field}`, '') = '' or `tab{doctype}`.`{field}` in "
		f"(select `name` from `tabEmployee` where `company` in ({names})))"
		for field in employee
	]
	if party:
		conditions.append(
			f"(ifnull(`tab{doctype}`.`party_type`, '') != 'Employee' or `tab{doctype}`.`{party}` in "
			f"(select `name` from `tabEmployee` where `company` in ({names})))"
		)
	return " and ".join(conditions)


def is_covered(doctype):
	"""Payroll, people and stored reports: the records that parts 2 to 4 limit."""
	return bool(
		doctype in RECORD_DOCTYPES
		or doctype in DISABLED_DOCTYPES
		or doctype == "Prepared Report"
		or (
			frappe.db.exists("DocType", doctype)
			and (frappe.get_meta(doctype).module in PEOPLE_MODULES or any(people_fields(doctype)) or party_field(doctype))
		)
	)


def reference_query_conditions(user=None, doctype=None):
	"""permission_query_conditions hook for REFERENCES. These lists show names and titles of records that the user may not open.

	For a payroll user what belongs to a covered record is left out of the list. Files and tags stay visible on the record itself.
	"""
	user = user or frappe.session.user
	if not scoped(user) or doctype not in REFERENCES:
		return ""
	covered = {*RECORD_DOCTYPES, *DISABLED_DOCTYPES, "Prepared Report"}
	covered |= set(frappe.get_all("DocType", filters={"module": ["in", PEOPLE_MODULES]}, pluck="name"))
	for table, parent in (("DocField", "parent"), ("Custom Field", "dt")):
		covered |= set(frappe.get_all(table, filters={"fieldname": "employee", "options": "Employee"}, pluck=parent))
	names = ", ".join(frappe.db.escape(d, percent=False) for d in sorted(covered))
	target, name = (f"`tab{doctype}`.`{field}`" for field in REFERENCES[doctype])
	conditions = [f"ifnull({target}, '') not in ({names})"]
	# a contract or a payment only if its party is an Employee of another Company
	companies = ", ".join(frappe.db.escape(c, percent=False) for c in allowed_companies(user)) or "NULL"
	parties = set(frappe.get_all("DocField", filters={"fieldtype": "Dynamic Link", "options": "party_type"}, pluck="parent"))
	parties = parties - covered - set(frappe.get_all("DocType", filters={"istable": 1}, pluck="name"))
	conditions += [
		f"({target} != {frappe.db.escape(d, percent=False)} or {name} not in (select `name` from `tab{d}` where `party_type` = 'Employee' "
		f"and `{party_field(d)}` not in (select `name` from `tabEmployee` where `company` in ({companies}))))"
		for d in sorted(parties)
		if party_field(d) and frappe.db.table_exists(d) and doctype != d
	]
	return f"({target} is null or ({' and '.join(conditions)}))"


def _as_saved_and_handed_in(doc, fields):
	"""The values of these fields in the saved record and in the one that the user hands in. Both must be allowed."""
	saved = frappe.db.get_value(doc.doctype, doc.name, fields, as_dict=True) if doc.name else None
	return {tuple(values.get(field) for field in fields) for values in filter(None, (saved, doc))}


def reference_has_permission(doc, ptype=None, user=None):
	"""has_permission hook for REFERENCES. Who may not read the covered record may not read what holds its name."""
	user = user or frappe.session.user
	if user in BREAK_GLASS:
		return True
	for target, name in _as_saved_and_handed_in(doc, REFERENCES[doc.doctype]):
		if not (target and name) or not is_covered(target) or not frappe.db.exists(target, name):
			continue
		if party_field(target) and not _limited(target, name):
			continue  # a contract with a customer
		if not frappe.has_permission(target, "read", doc=name, user=user):
			return False
	return True


def _no_share(doctype, name):
	if doctype == "EMP501 Reconciliation":
		return False
	return (
		doctype in ENABLED_DOCTYPES
		or doctype in DISABLED_DOCTYPES
		or doctype in RECORD_DOCTYPES
		or (doctype == "Prepared Report" and _is_payroll_report_name(frappe.db.get_value(doctype, name, "report_name")))
	)


def check_share(doc, method=None):
	"""doc_events validate hook for DocShare. The framework gives a shared record without asking the checks above."""
	if _no_share(doc.share_doctype, doc.share_name):
		frappe.throw(_("Payroll records cannot be shared."), frappe.PermissionError, title=_("Share refused"))
	if _foreign_share(doc):
		frappe.throw(
			_("This record is about people of a Company that the other user may not use. It cannot be shared with that user or with everyone."),
			frappe.PermissionError,
			title=_("Share refused"),
		)


def _limited(doctype, name):
	"""Is this a record that the checks above can refuse to a payroll user?"""
	if doctype in REFERENCES:
		target, target_name = frappe.db.get_value(doctype, name, REFERENCES[doctype]) or (None, None)
		if not (target and target_name and is_covered(target)):
			return False
		return not party_field(target) or _limited(target, target_name)
	if doctype == "Prepared Report":
		return _is_people_report_name(frappe.db.get_value(doctype, name, "report_name"))
	party = party_field(doctype)
	return any(people_fields(doctype)) or bool(party and frappe.db.get_value(doctype, name, "party_type") == "Employee")


def _open_to(doctype, name, allowed):
	"""May a payroll user with these Companies see this saved record?"""
	if doctype in REFERENCES:
		target, target_name = frappe.db.get_value(doctype, name, REFERENCES[doctype])
		return not frappe.db.exists(target, target_name) or (is_covered(target) and _open_to(target, target_name, allowed))
	if doctype == "Prepared Report" or doctype in DISABLED_DOCTYPES:
		return False
	doc = frappe.get_doc(doctype, name)
	if doctype in RECORD_DOCTYPES:
		return all(record_allowed(doctype, company, allowed) for company in companies_of(doc))
	return people_record_allowed(doc, allowed)


def _foreign_share(share, allowed=None):
	"""A share that would pass by the Company of a payroll user. The framework asks no hook once a record is shared.

	Other shares stay possible, because HRMS shares a leave application or a claim with its approver. allowed is given when the roles or the
	Companies of the user are about to change.
	"""
	if not frappe.db.exists(share.share_doctype, share.share_name) or not _limited(share.share_doctype, share.share_name):
		return False
	if share.everyone:
		return True
	if allowed is None:
		if not scoped(share.user):
			return False
		allowed = allowed_companies(share.user)
	return not _open_to(share.share_doctype, share.share_name, allowed)


def _check_shares(user, allowed):
	"""Before a user gets a payroll role or loses a Company: what was shared with the user before must fit."""
	fields = ["name", "user", "everyone", "share_doctype", "share_name"]
	for share in frappe.get_all("DocShare", filters={"user": user}, fields=fields):
		if _no_share(share.share_doctype, share.share_name) or _foreign_share(share, allowed):
			frappe.throw(
				_("{0} {1} is shared with {2}, who may not use its Company. Remove that share first.").format(
					share.share_doctype, share.share_name, user
				),
				frappe.PermissionError,
				title=_("Shared record"),
			)


def payroll_shares():
	"""Names of the saved shares that check_share would refuse. Must be empty before the control is relied on."""
	rows = frappe.get_all("DocShare", fields=["name", "user", "everyone", "share_doctype", "share_name"])
	return [r.name for r in rows if _no_share(r.share_doctype, r.share_name) or _foreign_share(r)]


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
		"""Also true for a saved copy of a payroll report, whatever module and DocType the copy names."""
		return is_payroll_report(self.name, self.module, self.ref_doctype) or bool(
			self.reference_report and _is_payroll_report_name(self.reference_report)
		)

	def _refuse_people_report(self, *users):
		if self._payroll:
			return  # these have their own rule
		if any(scoped(user) for user in users if user) and _is_people_report_name(self.name, run=True):
			_deny(_("The report {0} is about employees and is switched off for users with a payroll role.").format(self.name))

	def _refuse_party_list(self, filters, *users):
		if self.name not in PARTY_LIST_REPORTS or not any(scoped(user) for user in users if user):
			return
		if isinstance(filters, str):
			filters = json.loads(filters or "{}")
		party_type = filters.get("party_type") if isinstance(filters, dict) else None
		if not isinstance(party_type, str) or party_type not in OPEN_PARTY_TYPES:
			_deny(_("With a payroll role you may run the report {0} only for {1}.").format(self.name, ", ".join(OPEN_PARTY_TYPES)))

	def is_permitted(self):
		self._refuse_people_report(frappe.session.user)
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
		self._refuse_people_report(frappe.session.user, frappe.flags.payroll_report_user)
		self._refuse_party_list(filters, frappe.session.user, frappe.flags.payroll_report_user)
		if not self._payroll:
			return run(filters)
		check_enabled(self)
		self.disable_prepared_report_automation = 1
		# the session user, and the user for whom an e-mailed report is run
		users = {frappe.session.user, frappe.flags.payroll_report_user or frappe.session.user} - BREAK_GLASS
		for user in sorted(users):
			filters = scoped_filters(filters, user)
		res = run(filters if users else scoped_filters(filters, frappe.session.user))
		if any(res and len(res) > 1 and foreign_rows(res[0], res[1], allowed_companies(user)) for user in users):
			_deny(_("The result held records that are not proven to belong to your Company and was not shown."))
		return res

	def run_query_report(self, filters=None, user=None, *args, **kwargs):
		"""E-mailed reports run in the background for another user than the session user."""
		if self._payroll:
			check_enabled(self)
			filters = scoped_filters(filters, user or frappe.session.user)
		# set for every report, because the framework may go on to run another report than this one
		before = frappe.flags.payroll_report_user
		frappe.flags.payroll_report_user = user
		try:
			return super().run_query_report(filters, user, *args, **kwargs)
		finally:
			frappe.flags.payroll_report_user = before

	def run_standard_report(self, filters, limit, user):
		if self._payroll:
			check_enabled(self)
			filters = scoped_filters(filters, user or frappe.session.user)
		return super().run_standard_report(filters, limit, user)


def _is_payroll_report_name(name):
	seen = set()
	while name and name not in seen:
		seen.add(name)
		row = frappe.db.get_value("Report", name, ["name", "module", "ref_doctype", "reference_report"], as_dict=True)
		if not row:
			return False
		if is_payroll_report(row.name, row.module, row.ref_doctype):
			return True
		name = row.reference_report
	return False


def _is_people_report_name(name, run=False):
	"""True for a report about employees. With run=True only for reports with their own query, which do not ask for the record permissions."""
	seen = set()
	while name and name not in seen:
		seen.add(name)
		row = frappe.db.get_value("Report", name, ["module", "ref_doctype", "report_type", "reference_report"], as_dict=True)
		if not row:
			return False
		if not (run and row.report_type == "Report Builder") and (
			row.module in PEOPLE_MODULES
			or row.ref_doctype in RECORD_DOCTYPES
			or frappe.db.get_value("DocType", row.ref_doctype, "module") in PEOPLE_MODULES
			or (row.ref_doctype and any(people_fields(row.ref_doctype)))
		):
			return True
		name = row.reference_report
	return False


def _is_party_list(name):
	"""One of PARTY_LIST_REPORTS or a saved copy of it."""
	seen = set()
	while name and name not in seen:
		if name in PARTY_LIST_REPORTS:
			return True
		seen.add(name)
		name = frappe.db.get_value("Report", name, "reference_report")
	return False


def check_mailed_report(doc, method=None):
	"""doc_events validate hook for Auto Email Report. Such a report runs with the rights of the user that it names."""
	user = frappe.session.user
	if user in BREAK_GLASS or doc.user == user:
		return
	if _is_payroll_report_name(doc.report) or _is_people_report_name(doc.report) or (scoped(user) and _is_party_list(doc.report)):
		_deny(_("This report can only be e-mailed with your own rights. Set the user of this record to yourself."))


def check_prepared_report(doc, method=None):
	if _is_payroll_report_name(doc.report_name):
		_deny(_("Payroll reports are not stored. Run the report directly."))


def _stored_report_refused(name, user):
	return _is_payroll_report_name(name) or (scoped(user) and _is_people_report_name(name))


def prepared_report_has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	names = _as_saved_and_handed_in(doc, ("report_name",))
	return user in BREAK_GLASS or not any(_stored_report_refused(name, user) for (name,) in names)


def prepared_report_query_conditions(user=None, doctype=None):
	"""permission_query_conditions hook for Prepared Report. The filters of a stored report can name an employee."""
	user = user or frappe.session.user
	if user in BREAK_GLASS:
		return ""
	refused = [name for name in frappe.get_all("Report", pluck="name") if _stored_report_refused(name, user)]
	names = ", ".join(frappe.db.escape(name, percent=False) for name in sorted(refused))
	return f"ifnull(`tabPrepared Report`.`report_name`, '') not in ({names})" if names else ""


# ---------------------------------------------------------------------------
# Functions of HRMS and Frappe that ask for no permission (OPEN_FUNCTIONS in payroll_release.py)
# ---------------------------------------------------------------------------


def close_open_search():
	"""before_request hook. A search box sends the name of its function as a value.

	A request that calls the function itself is covered by override_whitelisted_methods in hooks.py.
	"""
	form = frappe.local.form_dict or {}
	query = form.get("query")
	if isinstance(query, str) and query in OPEN_FUNCTIONS:
		form["query"] = OPEN_FUNCTIONS[query]


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def payroll_entries_for_journal(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None = None
) -> list:
	"""The search of HRMS for a journal entry, with the permissions of the user."""
	if not frappe.has_permission("Payroll Entry", "read"):
		return []
	used = frappe.get_all("Journal Entry Account", {"reference_type": "Payroll Entry"}, pluck="reference_name")
	return frappe.get_list(
		"Payroll Entry",
		filters=[["docstatus", "=", 1], ["name", "not in", used or [""]], [searchfield, "like", f"%{txt}%"]],
		order_by="name",
		limit_start=start,
		limit_page_length=page_len,
		as_list=True,
	)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def employees_for_payroll(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None = None
) -> list:
	"""The search of HRMS for the employees of a payroll entry, only for one Company that the user may use."""
	from hrms.payroll.doctype.payroll_entry.payroll_entry import employee_query

	user = frappe.session.user
	company = (filters or {}).get("company")
	# the DocType that is filled in, and the three that the search reads
	if not all(
		frappe.has_permission(needed, "read")
		for needed in ("Payroll Entry", "Employee", "Salary Structure", "Salary Structure Assignment")
	):
		return []
	if not isinstance(company, str) or (scoped(user) and company not in allowed_companies(user)):
		return []
	return employee_query(doctype, txt, searchfield, start, page_len, filters)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def approvers_for_employee(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None = None
) -> list:
	"""The search of HRMS for the approvers of an employee, only for an Employee that the user may read."""
	from hrms.hr.doctype.department_approver.department_approver import get_approvers

	employee = (filters or {}).get("employee")
	if not isinstance(employee, str) or not frappe.has_permission("Employee", "read", employee):
		return []
	department = filters.get("department")
	if department and not isinstance(department, str):
		return []
	if department and frappe.db.get_value("Department", department, "company") not in (
		None, "", frappe.db.get_value("Employee", employee, "company")
	):
		return []
	return get_approvers(doctype, txt, searchfield, start, page_len, filters)


@frappe.whitelist()
def additional_salary_for_referral(employee_referral: str):
	"""The function of HRMS that fills in an additional salary from an employee referral, only for a referral that the user may read."""
	from hrms.hr.doctype.employee_referral.employee_referral import create_additional_salary

	frappe.has_permission("Employee Referral", "read", employee_referral, throw=True)
	return create_additional_salary(employee_referral)


@frappe.whitelist()
def tagged_records(doctype: str, tag: str):
	"""The function of Frappe that finds the records with a tag, with the permissions of the user."""
	return frappe.get_list(doctype, filters={"_user_tags": ["like", tag]}, fields=["name"], as_list=True, limit=0)
