def migrate(cr, version):
    """The name of a department journal line is now built as "<Department> <Salary Rule>",
    the optional GL account names of the salary rules and department exceptions are removed."""
    for table, column in (
        ("hr_salary_rule", "dist_gl_name"),
        ("hr_salary_rule_department_account", "gl_name"),
    ):
        cr.execute('ALTER TABLE "%s" DROP COLUMN IF EXISTS "%s"' % (table, column))
