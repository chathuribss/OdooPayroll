from odoo import SUPERUSER_ID, api

KNOWN_CATEGORY_CODES = {"BASIC", "ALW", "PBSSALW", "DED"}


def migrate(cr, version):
    """Keep the current journal entries after the upgrade:
    - "Include in Distribution" is now the only switch: untick the included rules that were skipped
      before because of their category (Gross, Net, EPF, ETF ...).
    - The Distribution Rules are now applied only to the rules with "Apply Distribution Rules":
      tick it on Basic Salary only."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    rules = env["hr.salary.rule"].with_context(active_test=False).search([("dist_include", "=", True)])
    skipped = env["hr.salary.rule"]
    for rule in rules.filtered(lambda r: r.dist_type == "auto"):
        category, known = rule.category_id, False
        while category and not known:
            known = (category.code or "").upper() in KNOWN_CATEGORY_CODES
            category = category.parent_id
        if not known:
            skipped |= rule
    skipped.write({"dist_include": False})
    (rules - skipped).filtered(lambda r: (r.code or "").upper() == "BASIC").write({"dist_apply_split": True})
