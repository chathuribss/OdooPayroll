from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# Category codes used when a rule is left on "Automatic"
EARNING_CATEGORY_CODES = {"BASIC", "ALW", "PBSSALW"}
DEDUCTION_CATEGORY_CODES = {"DED"}


class HrSalaryRule(models.Model):
    _inherit = "hr.salary.rule"

    dist_include = fields.Boolean(
        string="Include in Distribution",
        default=False,
        help="Only the salary rules with this option get a journal entry in the distribution. "
        "Leave it off for rules like Gross, Net ...",
    )
    dist_hide_summary = fields.Boolean(
        string="Hide in Summary",
        default=False,
        help="Leave this salary rule out of the Summary of the distributions (Salary Rules by Department, "
        "Total Earnings, Total Deductions, Net Cost, Re-allocated) and of the Excel Summary sheet. "
        "Its journal entry, employee details and SAP posting are not changed.",
    )
    dist_apply_split = fields.Boolean(
        string="Apply Distribution Rules",
        default=False,
        help="Split this salary rule between departments with the Distribution Rules and the employee "
        "specific percentages (e.g. Basic Salary). Off: 100% stays on the employee's own department.",
    )
    dist_no_department = fields.Boolean(
        string="Single Entry (No Departments)",
        default=False,
        help="The journal entry of this salary rule has only two lines: the rule account and the payable, "
        "for the batch total, instead of one line per department.",
    )
    dist_ap_invoice = fields.Boolean(
        string="AP Invoice",
        default=False,
        help="This salary rule goes to SAP as an AP invoice of the supplier instead of a journal entry.",
    )
    dist_supplier_code = fields.Char(
        string="Supplier Code",
        help="SAP B1 supplier (business partner) code of the AP invoice, e.g. V00012.",
    )
    dist_special_account = fields.Boolean(
        string="Special Account Policy",
        default=False,
        help="The journal entry of this salary rule has two lines only, on the special debit and credit "
        "accounts below, for the batch total. Used when the filled accounts are complete; otherwise the "
        "normal department / payable lines are used.",
    )
    dist_special_debit_gl_code = fields.Char(string="Debit GL Account Code", help="e.g. 205410")
    dist_special_debit_sys_code = fields.Char(string="Debit SYS Code", help="e.g. _SYS00000002354")
    dist_special_credit_gl_code = fields.Char(string="Credit GL Account Code", help="e.g. 205320")
    dist_special_credit_sys_code = fields.Char(string="Credit SYS Code", help="e.g. _SYS00000000704")
    dist_type = fields.Selection(
        [
            ("auto", "Automatic (by Category)"),
            ("earning", "Earning (Dr Departments / Cr Payable)"),
            ("deduction", "Deduction (Dr Payable / Cr Departments)"),
        ],
        string="Distribution Type",
        default="auto",
        required=True,
        help="Automatic: Basic / Allowance categories are earnings, the Deduction category is a deduction. "
        "Any other category is an earning when the batch total is positive and a deduction when it is negative.",
    )
    dist_gl_code = fields.Char(string="GL Account Code", help="Default account of every department, e.g. 601110")
    dist_sys_code = fields.Char(string="SYS Code", help="SAP B1 account code, e.g. _SYS00000002427")
    dist_department_account_ids = fields.One2many(
        "hr.salary.rule.department.account", "salary_rule_id", string="Department Exceptions"
    )
    dist_removal_department_ids = fields.Many2many(
        "hr.department",
        "hr_salary_rule_dist_removal_department_rel",
        "salary_rule_id",
        "department_id",
        string="Removal Departments",
        help="The journal entry of this salary rule is created without these departments "
        "(their amounts are left out, the payable is reduced accordingly).",
    )
    dist_employee_ids = fields.Many2many(
        "hr.employee",
        "hr_salary_rule_dist_employee_rel",
        "salary_rule_id",
        "employee_id",
        string="Journal Employees",
        help="In the departments of these employees (their Salary Journal Department), only the amounts of "
        "these employees go to the journal entry of this salary rule. The other departments are not affected. "
        "Empty: all the employees.",
    )
    dist_payable_gl_code = fields.Char(string="Payable GL Account Code", help="e.g. 205410")
    dist_payable_sys_code = fields.Char(string="Payable SYS Code", help="e.g. _SYS00000002354")
    dist_payable_gl_name = fields.Char(string="Payable GL Account Name", help="e.g. Staff Salary Payable")
    dist_payable_project_code = fields.Char(string="Payable Project", default="ADMIN")
    dist_payable_sbu_code = fields.Char(string="Payable SBU", default="0010")

    def _get_distribution_type(self):
        """Return "earning", "deduction", "none" (not included) or "sign"
        (included, category unknown: decided by the sign of the batch total)."""
        self.ensure_one()
        if not self.dist_include:
            return "none"
        if self.dist_type != "auto":
            return self.dist_type
        category = self.category_id
        while category:
            code = (category.code or "").upper()
            if code in EARNING_CATEGORY_CODES:
                return "earning"
            if code in DEDUCTION_CATEGORY_CODES:
                return "deduction"
            category = category.parent_id
        return "sign"

    def _get_distribution_account(self, department):
        """Return (gl_code, sys_code) of this rule for the department:
        the department exception when there is one, otherwise the account of the rule."""
        self.ensure_one()
        exception = self.dist_department_account_ids.filtered(lambda e: e.department_id == department)[:1]
        if exception:
            return exception.gl_code, exception.sys_code
        return self.dist_gl_code, self.dist_sys_code

    def _get_distribution_journal_filter(self):
        """Return a function (employee, department) -> bool telling if that amount goes to the journal entry:
        - the Removal Departments are left out;
        - the departments of the Journal Employees (their Salary Journal Department) only take the amounts
          of those employees; every other department takes the amounts of all the employees."""
        self.ensure_one()
        removed = self.dist_removal_department_ids
        employees = self.dist_employee_ids
        restricted = self.env["hr.department"].union(*(e._get_salary_journal_department() for e in employees))

        def keep(employee, department):
            if department in removed:
                return False
            return department not in restricted or employee in employees
        return keep

    def _has_distribution_special_accounts(self):
        """True when the Special Account Policy is on and its debit and credit accounts are filled."""
        self.ensure_one()
        return bool(self.dist_special_account and all(
            (code or "").strip() for code in (
                self.dist_special_debit_gl_code, self.dist_special_debit_sys_code,
                self.dist_special_credit_gl_code, self.dist_special_credit_sys_code)))

    def _get_distribution_special_account(self, side):
        """Return (gl_code, sys_code) of the special "debit" or "credit" account."""
        self.ensure_one()
        if side == "debit":
            return self.dist_special_debit_gl_code, self.dist_special_debit_sys_code
        return self.dist_special_credit_gl_code, self.dist_special_credit_sys_code

    def _get_distribution_payable_account(self):
        """Return (gl_code, sys_code) of the payable line of this rule."""
        self.ensure_one()
        return self.dist_payable_gl_code, self.dist_payable_sys_code

    def _get_distribution_entry_name(self, department):
        """Name of a department journal line, e.g. "PBSS SMB Basic Salary"."""
        self.ensure_one()
        return "%s %s" % (department.name, self.name) if department else self.name


class HrSalaryRuleDepartmentAccount(models.Model):
    _name = "hr.salary.rule.department.account"
    _description = "Salary Rule Department Account"
    _order = "salary_rule_id, sequence, id"

    sequence = fields.Integer(default=10)
    salary_rule_id = fields.Many2one("hr.salary.rule", string="Salary Rule", required=True, ondelete="cascade")
    department_id = fields.Many2one("hr.department", string="Department", required=True, ondelete="cascade")
    sys_code = fields.Char(
        string="SYS Code",
        help="SAP B1 account code, e.g. _SYS00000002295. Required to validate a distribution using this line.",
    )
    gl_code = fields.Char(string="GL Account Code", required=True, help="e.g. 105618")

    @api.depends("department_id", "gl_code")
    def _compute_display_name(self):
        for line in self:
            line.display_name = "%s: %s" % (line.department_id.name or "", line.gl_code or "")

    @api.constrains("salary_rule_id", "department_id")
    def _check_unique_department(self):
        for rule in self.salary_rule_id:
            departments = rule.dist_department_account_ids.department_id
            if len(departments) != len(rule.dist_department_account_ids):
                raise ValidationError(_(
                    "A department is added more than once in the department exceptions of %s.", rule.name
                ))
