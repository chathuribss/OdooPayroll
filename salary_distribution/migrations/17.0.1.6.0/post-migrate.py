def migrate(cr, version):
    """New Salary Journal Department on the employee: start with the employee's department,
    to be corrected manually where it is different."""
    cr.execute("""
        UPDATE hr_employee
           SET salary_journal_department_id = department_id
         WHERE salary_journal_department_id IS NULL
           AND department_id IS NOT NULL
    """)
