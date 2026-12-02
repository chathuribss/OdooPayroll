from odoo import SUPERUSER_ID, api


def _column_exists(cr, table, column):
    cr.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = %s", (table, column)
    )
    return bool(cr.fetchone())


def _table_exists(cr, table):
    cr.execute("SELECT 1 FROM information_schema.tables WHERE table_name = %s", (table,))
    return bool(cr.fetchone())


def migrate(cr, version):
    """Accounts are now plain GL Account Code + SYS Code on the salary rule (with department exceptions)
    and on the salary structure (payable). Convert the configuration of the previous versions:
    - 17.0.1.0.0: department override account as text (dist_gl_code / dist_gl_name)
    - 17.0.1.1.0: G/L account records, department override account and account exceptions
    """
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    accounts = {}
    if _table_exists(cr, "salary_distribution_gl_account"):
        cr.execute("SELECT id, code, sap_code, name FROM salary_distribution_gl_account")
        accounts = {row[0]: row[1:] for row in cr.fetchall()}

    # salary rule default account
    if _column_exists(cr, "hr_salary_rule", "dist_gl_account_id"):
        cr.execute("SELECT id, dist_gl_account_id FROM hr_salary_rule WHERE dist_gl_account_id IS NOT NULL")
        for rule_id, account_id in cr.fetchall():
            code, sys_code, _name = accounts.get(account_id, (None, None, None))
            cr.execute(
                "UPDATE hr_salary_rule SET dist_gl_code = %s, dist_sys_code = %s WHERE id = %s",
                (code, sys_code, rule_id),
            )

    # payable account of the structures
    if _column_exists(cr, "hr_payroll_structure", "dist_payable_account_id"):
        cr.execute(
            "SELECT id, dist_payable_account_id FROM hr_payroll_structure WHERE dist_payable_account_id IS NOT NULL"
        )
        for struct_id, account_id in cr.fetchall():
            code, sys_code, name = accounts.get(account_id, (None, None, None))
            cr.execute(
                "UPDATE hr_payroll_structure SET dist_payable_gl_code = %s, dist_payable_sys_code = %s, "
                "dist_payable_gl_name = %s WHERE id = %s",
                (code, sys_code, name, struct_id),
            )

    # department exceptions: 1. explicit rule + department exceptions
    exceptions = {}
    if _table_exists(cr, "salary_distribution_account_mapping"):
        cr.execute("SELECT salary_rule_id, department_id, gl_account_id FROM salary_distribution_account_mapping")
        for rule_id, department_id, account_id in cr.fetchall():
            code, sys_code, name = accounts.get(account_id, (None, None, None))
            exceptions[(rule_id, department_id)] = (code, sys_code, name)

    # 2. department override account, applied to every distributed salary rule
    department_accounts = {}
    if _column_exists(cr, "hr_department", "dist_gl_account_id"):
        cr.execute("SELECT id, dist_gl_account_id FROM hr_department WHERE dist_gl_account_id IS NOT NULL")
        for department_id, account_id in cr.fetchall():
            department_accounts[department_id] = accounts.get(account_id, (None, None, None))
    elif _column_exists(cr, "hr_department", "dist_gl_code"):
        cr.execute("SELECT id, dist_gl_code, dist_gl_name FROM hr_department WHERE COALESCE(dist_gl_code, '') != ''")
        for department_id, code, name in cr.fetchall():
            department_accounts[department_id] = (code, None, name)
    if department_accounts:
        rules = env["hr.salary.rule"].search([]).filtered(lambda r: r._get_distribution_type() != "none")
        for rule in rules:
            for department_id, values in department_accounts.items():
                exceptions.setdefault((rule.id, department_id), values)

    Exception = env["hr.salary.rule.department.account"]
    existing = {(e.salary_rule_id.id, e.department_id.id) for e in Exception.search([])}
    vals_list = [
        {
            "salary_rule_id": rule_id,
            "department_id": department_id,
            "gl_code": code,
            # a missing SYS Code is flagged on the journal and blocks the validation until completed
            "sys_code": sys_code,
        }
        for (rule_id, department_id), (code, sys_code, _name) in exceptions.items()
        if code and (rule_id, department_id) not in existing
    ]
    if vals_list:
        Exception.create(vals_list)

    # computed journal lines keep their SAP code
    if _column_exists(cr, "salary_distribution_journal", "sap_code"):
        cr.execute("UPDATE salary_distribution_journal SET sys_code = sap_code WHERE sys_code IS NULL")

    for table, column in (
        ("hr_salary_rule", "dist_gl_account_id"),
        ("hr_payroll_structure", "dist_payable_account_id"),
        ("hr_department", "dist_gl_account_id"),
        ("hr_department", "dist_gl_code"),
        ("hr_department", "dist_gl_name"),
        ("salary_distribution_journal", "gl_account_id"),
        ("salary_distribution_journal", "sap_code"),
    ):
        if _column_exists(cr, table, column):
            cr.execute('ALTER TABLE "%s" DROP COLUMN "%s"' % (table, column))
    # models removed in this version
    for table in ("salary_distribution_account_mapping", "salary_distribution_gl_account",
                  "salary_distribution_gl_account_import"):
        cr.execute('DROP TABLE IF EXISTS "%s" CASCADE' % table)
