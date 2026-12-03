FIELDS = [
    "dist_payable_gl_code",
    "dist_payable_sys_code",
    "dist_payable_gl_name",
    "dist_payable_project_code",
    "dist_payable_sbu_code",
]


def migrate(cr, version):
    """The payable account moves from the salary structure to each salary rule:
    every rule starts with the payable account of its structure."""
    for field in FIELDS:
        cr.execute("ALTER TABLE hr_salary_rule ADD COLUMN IF NOT EXISTS %s varchar" % field)
    cr.execute(
        """
        SELECT column_name FROM information_schema.columns
         WHERE table_name = 'hr_payroll_structure' AND column_name = ANY(%s)
        """,
        [FIELDS],
    )
    existing = [row[0] for row in cr.fetchall()]
    if existing:
        cr.execute(
            "UPDATE hr_salary_rule r SET %s FROM hr_payroll_structure s WHERE s.id = r.struct_id"
            % ", ".join("%s = COALESCE(r.%s, s.%s)" % (f, f, f) for f in existing)
        )
    # rules without a structure value get the previous defaults
    cr.execute("UPDATE hr_salary_rule SET dist_payable_project_code = 'ADMIN' WHERE dist_payable_project_code IS NULL")
    cr.execute("UPDATE hr_salary_rule SET dist_payable_sbu_code = '0010' WHERE dist_payable_sbu_code IS NULL")
