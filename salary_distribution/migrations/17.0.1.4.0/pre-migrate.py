def migrate(cr, version):
    """The "Exclude" Distribution Type is replaced by the "Include in Distribution" option:
    excluded rules become not included, with the Automatic type."""
    cr.execute("ALTER TABLE hr_salary_rule ADD COLUMN IF NOT EXISTS dist_include boolean")
    cr.execute("UPDATE hr_salary_rule SET dist_include = COALESCE(dist_type, 'auto') != 'none'")
    cr.execute("UPDATE hr_salary_rule SET dist_type = 'auto' WHERE dist_type = 'none'")
